"""Dialogue-only normalization; the skill model owns parameter validation."""
import json
import math
import re
from decimal import Decimal
from backend.skill_runtime.models import RealNetworkParameters

PARAMETER_FIELDS = frozenset({
    'area_mode', 'location', 'radius_km', 'center_lon', 'center_lat', 'bbox',
    'vehicle_classes', 'tls_type', 'include_pedestrians', 'network_name',
    'network_type', 'nx', 'ny', 'road_length_m', 'lanes', 'output_dir', 'upload_id',
})
AFFIRMATIVE = frozenset({'确认', '是', '确认生成', '确定', '确认执行', '确认提交', '开始执行', '确认修改'})
NEGATIVE = frozenset({'取消', '不', '否', '不生成', '不要生成'})


def check_radius(value, message):
    matches = re.findall(r"(?:半径(?:为|是|改为)?\s*[:：]?\s*|^\s*)([+−负-]?\s*\d+(?:\.\d+)?)\s*(千米|公里|米|km|m)", message, re.I)
    if matches:
        raw, unit = matches[-1]
        expected = Decimal(re.sub(r"\s+", "", raw.replace("−", "-").replace("负", "-"))) / (1000 if unit.lower() in ("米", "m") else 1)
        if expected <= 0:
            raise ValueError("原文半径非正，请用户提供正半径，不能代替用户改符号")
        if value is not None and expected != Decimal(str(value)):
            raise ValueError("半径与原文不一致，按原单位换算成公里并保留符号")


def explicit_confirmation(text):
    value = re.sub(r'\s+', '', text or '').rstrip('。！!')
    # Full-message approval only. A question, negation, edited parameter or path cannot authorize.
    if re.fullmatch(
        r'(?:(?:我)?(?:已(?:经)?(?:核对|确认|检查)(?:过)?(?:参数|信息|内容)?|'
        r'(?:目前|当前|这些|以上)?(?:参数|信息|内容)(?:均|都)?(?:正确|无误|没问题|核对无误))[，,。！!]*)*'
        r'(?:请|麻烦)?(?:你)?(?:帮我)?(?:现在|直接|可以)?(?:开始|继续|确认)?'
        r'(?:执行|提交|完成|确认生成|确认提交|确认执行)(?:本次|当前|这个|该)?'
        r'(?:任务|路网生成任务|车流生成任务)?(?:吧|即可)?', value):
        return True
    if value in AFFIRMATIVE:
        return True
    if value in NEGATIVE:
        return False
    return None


def normalize_updates(updates):
    if not isinstance(updates, dict) or set(updates) - PARAMETER_FIELDS:
        raise ValueError('包含未知参数')
    result = dict(updates)
    for key, value in result.items():
        if key == 'include_pedestrians':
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
            # StrictInt rejects fractions with a field location, so other valid inputs survive.
            if key in {'nx', 'ny', 'lanes'} and result[key].is_integer():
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
        elif key == 'vehicle_classes':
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
