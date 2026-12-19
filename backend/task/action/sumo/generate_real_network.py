from backend.domain.messages import BotMessage, FocusedObject
import asyncio
import httpx
from backend.config.config import settings
from backend.infrastructure.sumo.real_network import resolve_place_area
from backend.task.action.base import Action, ActionResult
from backend.task.flow.confirmation import confirmed_payload
from backend.task.flow.output import normalize_directory
from backend.task.flow.parameters import normalized_parameters, parameter_model
from backend.infrastructure.logging import logger


class PrepareNetworkSummary(Action):
    name = 'action_prepare_network_summary'

    def __init__(self, job_manager=None):
        self.job_manager = job_manager

    async def run(self, state, action_kwargs):
        task = state.active_task
        network_type = task.slots.setdefault('network_type', 'real')
        if network_type == 'real':
            task.slots.setdefault('vehicle_classes', ['passenger'])
            task.slots.setdefault('tls_type', 'static')
            task.slots.setdefault('include_pedestrians', False)
            task.slots.setdefault('network_name', 'real_network')
        normalize_directory(task.slots)
        task.slots.pop('_resolution_error', None)
        task.slots.pop('_retry_location', None)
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
                task.slots['_resolution_error'] = True
                task.slots['_retry_location'] = task.slots.pop('location')
                task.slots.pop('bbox', None)
                return ActionResult(messages=[BotMessage(text=f'地名范围暂未确定：{reason}。回复“请重试”可重新解析该地名，也可提供更完整的地名或更换生成方式。')])
        if task.slots.get('upload_id') and self.job_manager is not None:
            store = getattr(self.job_manager, 'upload_store', None)
            if store is not None:
                selected = task.slots.get('_upload_descriptor') or {}
                reused = selected.get('type') == 'region_input' and selected.get('id') == task.slots['upload_id']
                scope = {'session_id': state.current_session_id} if reused else {'task_id': task.task_id}
                descriptor = await asyncio.to_thread(store.get, state.user_id, task.slots['upload_id'],
                                                     zone_ids=task.slots.get('zone_ids'), **scope)
                if task.slots.get('area_mode') not in descriptor['available_modes']:
                    raise ValueError('上传文件不支持所选生成模式')
                task.slots['bbox'] = descriptor['bbox']
                task.slots['_upload_descriptor'] = descriptor
        model = parameter_model(task.slots)
        missing = model.required_missing()
        if missing:
            raise ValueError(f'Missing required network parameters: {missing}')
        task.summary = '请确认路网生成参数：\n' + model.summary()
        if task.slots.get('_resolved_place',{}).get('surroundings_m'):
            task.summary += '\n该地名对应地标建筑，下载范围包含建筑边界外 800 m 的周边道路。'
        if task.slots.get('_upload_descriptor'):
            task.summary += '\n输入文件：' + task.slots['_upload_descriptor']['name'] + '；按覆盖边界框获取道路。'
        task.payload = normalized_parameters(task.slots)
        return ActionResult()


class GenerateRealNetwork(Action):
    name = 'action_generate_real_network'

    def __init__(self, job_manager=None):
        self.job_manager = job_manager

    async def run(self, state, action_kwargs):
        if self.job_manager is None:
            raise RuntimeError('Network job manager is not configured')
        message = await submit_generation(self.job_manager, state, confirmed_payload(state))
        return ActionResult(messages=[message])


async def submit_generation(manager, state, parameters, *, retry=False):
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
    text = (f'已重新提交{kind}生成任务，沿用上次确认的参数和输出设置，请稍等。'
            if retry else f'已提交{kind}生成任务，正在处理，请稍等。')
    obj = FocusedObject(type='job', id=str(job_id), title=f'{kind}生成任务',
                        attributes={'network_id': network_id, 'status': status})
    return BotMessage(text=text, object=obj)
