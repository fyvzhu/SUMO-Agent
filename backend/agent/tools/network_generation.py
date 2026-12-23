from backend.domain.messages import FocusedObject
import asyncio
import httpx
from backend.config.config import settings
from backend.infrastructure.sumo.real_network import resolve_place_area
from backend.domain.confirmation import confirmed_payload
from backend.domain.output_choice import normalize_directory
from backend.domain.network_parameters import normalized_parameters, parameter_model
from backend.infrastructure.logging import logger


from backend.domain.interaction import ActionResult, ask, choice_items
from backend.service.resource_service import FILE_MODES
from backend.skill_runtime.operation_labels import AREA_LABELS


def network_requirements(task):
    """Project the selected operation's unmet constraints, without a dialogue cursor."""
    slots = task.slots
    if not slots.get('network_type'):
        return ask(task, '路网类型', slot='network_type', items=choice_items(
            'network_type', {'real': '真实路网', 'simplified': '简化路网'}))
    if slots['network_type'] == 'real':
        mode = slots.get('area_mode')
        if not mode:
            return ask(task, '真实路网的地理范围', slot='area_mode', items=choice_items('area_mode', AREA_LABELS))
        if mode in FILE_MODES and not slots.get('upload_id'):
            constraint = {
                'polygon': 'GeoJSON 文件，包含 Polygon 或 MultiPolygon 边界',
                'od_extent': 'OD CSV 文件，必需字段 O_lon、O_lat、D_lon、D_lat（起终点经纬度）',
                'taz_extent': '交通分区 GeoJSON 或 Shapefile 压缩包，使用全部分区的联合外包矩形',
            }[mode]
            return ask(task, constraint, slot='upload_id', role=mode, resource_type=mode)
    missing = parameter_model(slots).required_missing()
    if missing:
        constraints = {
            'location': '城市、区县或地标的完整地名', 'center_lon': '中心点经度（WGS84）',
            'center_lat': '中心点纬度（WGS84）', 'radius_km': '半径（正数，公里或米）',
            'bbox': '边界框 bbox [西侧经度,南侧纬度,东侧经度,北侧纬度]',
            'nx': '横向路口节点数（整数）', 'ny': '纵向路口节点数（整数）',
            'road_length_m': '相邻路口间距（米，横纵方向相同）', 'lanes': '每个方向的车道数（整数，固定双向）',
        }
        return ask(task, '路网参数', questions={key: constraints[key] for key in missing})


class PrepareNetworkGeneration:

    def __init__(self, job_manager=None):
        self.job_manager = job_manager

    async def run(self, state):
        task = state.active_task
        pending = network_requirements(task)
        if pending is not None:
            return pending
        network_type = task.slots['network_type']
        if network_type == 'real':
            task.slots.setdefault('vehicle_classes', ['passenger'])
            task.slots.setdefault('tls_type', 'static')
            task.slots.setdefault('include_pedestrians', False)
            task.slots.setdefault('network_name', 'real_network')
        normalize_directory(task.slots)
        if task.slots.get('area_mode') == 'place_area' and not task.slots.get('_resolved_place'):
            try:
                async with httpx.AsyncClient(timeout=settings.http_timeout_seconds,
                                             headers={'User-Agent': settings.osm_user_agent}) as client:
                    box, candidate = await resolve_place_area(client, task.slots['location'])
                task.slots['bbox'] = box
                task.slots['_resolved_place'] = candidate
            except (ValueError, RuntimeError, httpx.HTTPError) as exc:
                reason = str(exc).strip() or type(exc).__name__
                logger.warning('地名范围解析失败 类型={} 原因={}', type(exc).__name__, reason)
                task.slots.pop('bbox', None)
                if not isinstance(exc, ValueError):
                    # The upstream lookup has exhausted its own bounded retries.
                    return ask(task, '地名服务不可用，已保留地点，可稍后重试',
                               diagnostic=reason, retryable=True)
                task.slots.pop('location', None)
                task.parameter_sources.pop('location', None)
                return ask(task, '地名解析失败',
                           slot='location', diagnostic=reason[:240])
        if task.slots.get('upload_id') and self.job_manager is not None:
            store = getattr(self.job_manager, 'upload_store', None)
            if store is not None:
                selected = task.slots.get('_upload_descriptor') or {}
                reused = selected.get('type') == 'region_input' and selected.get('id') == task.slots['upload_id']
                scope = {'session_id': state.current_session_id} if reused else {'task_id': task.task_id}
                descriptor = await asyncio.to_thread(store.get, state.user_id, task.slots['upload_id'], **scope)
                if task.slots.get('area_mode') not in descriptor['available_modes']:
                    raise ValueError('上传文件不支持所选生成模式')
                task.slots['bbox'] = descriptor['bbox']
                task.slots['_upload_descriptor'] = descriptor
        model = parameter_model(task.slots)
        missing = model.required_missing()
        if missing:
            raise ValueError(f'Missing required network parameters: {missing}')
        task.payload = normalized_parameters(task.slots)
        return ActionResult()


class SubmitNetworkGeneration:

    def __init__(self, job_manager=None):
        self.job_manager = job_manager

    async def run(self, state):
        if self.job_manager is None:
            raise RuntimeError('Network job manager is not configured')
        message = await submit_generation(self.job_manager, state, confirmed_payload(state))
        return message


async def submit_generation(manager, state, parameters):
    result = await manager.submit_network(
        owner_id=state.user_id, parameters=parameters,
        request_id=state.pending_turn.user_message.message_id, session_id=state.current_session_id)
    if not isinstance(result, dict):
        raise ValueError('submit_network returned an invalid result')
    job_id = result.get('job_id')
    if not isinstance(job_id, (str, int)) or not str(job_id):
        raise ValueError('submit_network must return job_id')
    network_id, status = result.get('network_id'), result.get('status')
    kind = '简化路网' if parameters.get('network_type') == 'simplified' else '真实路网'
    obj = FocusedObject(type='job', id=str(job_id), title=f'{kind}生成任务',
                        attributes={'network_id': network_id, 'status': status})
    return ActionResult(object=obj)
