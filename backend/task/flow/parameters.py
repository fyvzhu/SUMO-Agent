"""Dialogue-only normalization; the skill model owns parameter validation."""
import hashlib
import json
import math
from backend.skill_runtime.models import RealNetworkParameters

PARAMETER_FIELDS = frozenset({
    'area_mode', 'location', 'radius_km', 'center_lon', 'center_lat', 'bbox',
    'vehicle_classes', 'tls_type', 'include_pedestrians', 'network_name',
    'network_type', 'nx', 'ny', 'road_length_m', 'lanes', 'output_dir', 'upload_id', 'zone_ids',
})
INPUT_FIELDS = PARAMETER_FIELDS | {'user_confirmation'}
OUTPUT_FIELDS = frozenset({'job_id', 'network_id', 'status'})
AFFIRMATIVE = frozenset({'确认', '是', '生成', '确认生成', '确定'})
NEGATIVE = frozenset({'取消', '不', '否', '不生成'})


def explicit_confirmation(text):
    value = (text or '').strip().rstrip('。！!？?')
    if value in AFFIRMATIVE:
        return True
    if value in NEGATIVE:
        return False
    return None


def normalize_updates(updates):
    if not isinstance(updates, dict) or set(updates) - INPUT_FIELDS:
        raise ValueError('包含未知参数')
    result = dict(updates)
    for key, value in result.items():
        if key in {'user_confirmation', 'include_pedestrians'}:
            if type(value) is not bool:
                raise ValueError(f'{key} 必须是布尔值')
        elif key in {'radius_km', 'center_lon', 'center_lat', 'road_length_m', 'nx', 'ny', 'lanes'}:
            if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                raise ValueError(f'{key} 必须是数值')
            try:
                result[key] = float(value)
            except ValueError as exc:
                raise ValueError(f'{key} 必须是数值') from exc
            if not math.isfinite(result[key]):
                raise ValueError('数值必须有限')
            if key in {'nx', 'ny', 'lanes'}:
                if not result[key].is_integer():
                    raise ValueError(f'{key} 必须是整数')
                result[key] = int(result[key])
        elif key == 'bbox':
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except json.JSONDecodeError:
                    value = value.replace('，', ',').split(',')
            if not isinstance(value, (list, tuple)) or len(value) != 4:
                raise ValueError('bbox 必须是 [西,南,东,北] 四个数值')
            if any(isinstance(item, bool) for item in value):
                raise ValueError('bbox 不允许布尔值')
            try:
                result[key] = [float(item) for item in value]
            except (TypeError, ValueError) as exc:
                raise ValueError('bbox 必须是数值') from exc
            if not all(math.isfinite(item) for item in result[key]):
                raise ValueError('bbox 数值必须有限')
        elif key in {'vehicle_classes', 'zone_ids'}:
            if not isinstance(value, list) or not value or any(not isinstance(v, str) for v in value):
                raise ValueError('vehicle_classes 必须是非空字符串列表')
        elif not isinstance(value, str) or not value.strip():
            raise ValueError(f'{key} 必须是非空文本')
        else:
            result[key] = value.strip()
    return result


def parameter_model(slots):
    if slots.get('network_type') == 'simplified':
        from backend.skill_runtime.models import SimplifiedNetworkParameters
        model = SimplifiedNetworkParameters
    else:
        model = RealNetworkParameters
    data = {key: value for key, value in slots.items() if key in model.model_fields}
    return model.model_validate(data)


def normalized_parameters(slots):
    result = parameter_model(slots).model_dump(mode='json', exclude_none=True)
    result['network_type'] = slots.get('network_type', 'real')
    if slots.get('output_dir'):
        result['output_dir'] = slots['output_dir']
    return result


def fingerprint(slots):
    encoded = json.dumps(normalized_parameters(slots), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def awaiting_confirmation(state):
    task = state.active_task
    return bool(task and task.flow_id == 'real_network_generation'
                and task.step_id == 'confirm' and task.summary_fingerprint
                and state.pending_turn and task.summary_turn_id
                and task.summary_turn_id != state.pending_turn.user_message.message_id)
