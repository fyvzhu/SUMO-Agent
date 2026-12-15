from backend.domain.messages import BotMessage, FocusedObject
import asyncio
import httpx
from backend.config.config import settings
from backend.infrastructure.sumo.real_network import resolve_place_area
from backend.task.action.base import Action, ActionResult
from backend.task.flow.parameters import (normalized_parameters, fingerprint,
    explicit_confirmation, awaiting_confirmation, parameter_model)
from backend.infrastructure.logging import logger
from .session_scope import session_scope
from backend.task.flow.output import output_summary, output_directory_error
from backend.simulation.output_paths import OutputDirectoryError


class PrepareNetworkSummary(Action):
    name = 'action_prepare_network_summary'

    def __init__(self, job_manager=None):
        self.job_manager = job_manager

    async def run(self, state, action_kwargs):
        task = state.active_task
        task.slots.pop('_needs_summary', None)
        network_type = task.slots.setdefault('network_type', 'real')
        if network_type == 'real':
            task.slots.setdefault('vehicle_classes', ['passenger'])
            task.slots.setdefault('tls_type', 'static')
            task.slots.setdefault('include_pedestrians', False)
            task.slots.setdefault('network_name', 'real_network')
        if task.slots.get('output_dir'):
            from pathlib import Path
            task.slots['output_dir'] = str(Path(task.slots['output_dir']).expanduser().resolve())
        task.slots.pop('_resolution_error', None)
        if task.slots.get('area_mode') == 'place_area' and not task.slots.get('_resolved_place'):
            try:
                async with httpx.AsyncClient(timeout=settings.http_timeout_seconds,
                                             headers={'User-Agent': settings.osm_user_agent}) as client:
                    box, candidate = await resolve_place_area(client, task.slots['location'])
                task.slots['bbox'] = box
                task.slots['_resolved_place'] = candidate
            except (ValueError, RuntimeError, httpx.HTTPError) as exc:
                logger.warning('Place resolution failed error_type={} detail={}', type(exc).__name__, str(exc))
                task.slots['_resolution_error'] = True
                task.slots.pop('location', None)
                task.slots.pop('bbox', None)
                return ActionResult(messages=[BotMessage(text=f'地名范围暂未确定：{exc}。请补充更完整地名，或改用其他生成方式。')])
        if task.slots.get('upload_id') and self.job_manager is not None:
            store = getattr(self.job_manager, 'upload_store', None)
            if store is not None:
                descriptor = await asyncio.to_thread(store.get, state.user_id, task.slots['upload_id'],
                    task.task_id, task.slots.get('zone_ids'))
                if task.slots.get('area_mode') not in descriptor['available_modes']:
                    raise ValueError('上传文件不支持所选生成模式')
                task.slots['bbox'] = descriptor['bbox']
                task.slots['_upload_descriptor'] = descriptor
        model = parameter_model(task.slots)
        missing = model.required_missing()
        if missing:
            raise ValueError(f'Missing required network parameters: {missing}')
        task.slots.pop('user_confirmation', None)
        task.slots['summary'] = model.summary()
        if task.slots.get('_resolved_place',{}).get('surroundings_m'):
            task.slots['summary'] += '\n该地名对应地标建筑，下载范围包含建筑边界外 800 m 的周边道路。'
        if task.slots.get('_upload_descriptor'):
            task.slots['summary'] += '\n输入文件：' + task.slots['_upload_descriptor']['name'] + '；按覆盖边界框获取道路。'
        task.slots['summary'] += '\n' + output_summary(task.slots,state.current_session_id)
        task.summary_fingerprint = fingerprint(task.slots)
        task.summary_message_id = state.pending_turn.user_message.message_id
        task.summary_turn_id = state.pending_turn.user_message.message_id
        task.confirmed_fingerprint = None
        return ActionResult()


class ConfirmNetworkGeneration(Action):
    name = 'action_confirm_network_generation'

    async def run(self, state, action_kwargs):
        task = state.active_task
        task.slots.pop('user_confirmation', None)
        task.confirmed_fingerprint = None
        if not awaiting_confirmation(state):
            return ActionResult()
        answer = explicit_confirmation(state.pending_turn.user_message.text)
        if answer is False:
            task.slots['user_confirmation'] = False
            return ActionResult()
        if task.summary_fingerprint != fingerprint(task.slots):
            from backend.task.flow.network_policy import invalidate_confirmation
            invalidate_confirmation(task)
            task.slots['_needs_summary'] = True
            return ActionResult(messages=[BotMessage(text='任务参数说明已更新，请重新核对下方摘要后再确认。')])
        if answer is not None:
            task.slots['user_confirmation'] = answer
            task.confirmed_fingerprint = task.summary_fingerprint if answer else None
            if answer and task.action_request_id is None:
                task.action_request_id = state.pending_turn.user_message.message_id
        return ActionResult()


class CancelNetworkGeneration(Action):
    name = 'action_cancel_network_generation'

    async def run(self, state, action_kwargs):
        state.end_active_task()
        return ActionResult(messages=[BotMessage(text='已取消路网生成。')])


class GenerateRealNetwork(Action):
    name = 'action_generate_real_network'

    def __init__(self, job_manager=None):
        self.job_manager = job_manager

    async def run(self, state, action_kwargs):
        if self.job_manager is None:
            raise RuntimeError('Network job manager is not configured')
        task = state.active_task
        current_fingerprint = fingerprint(task.slots)
        if (task.confirmed_fingerprint != current_fingerprint
                or task.summary_fingerprint != current_fingerprint
                or not task.slots.get('user_confirmation') is True):
            raise ValueError('Explicit confirmation for current parameters is required')
        parameters = normalized_parameters(task.slots)
        request_id = task.action_request_id or state.pending_turn.user_message.message_id
        task.action_request_id = request_id
        task.slots.pop('_output_directory_error', None)
        try:
            result = await self.job_manager.submit_network(owner_id=state.user_id,
                parameters=parameters, request_id=request_id,**session_scope(self.job_manager,state))
        except OutputDirectoryError as exc:
            task.slots['_output_directory_error'] = True
            return ActionResult(messages=[BotMessage(text=output_directory_error(task, exc))])
        if not isinstance(result, dict):
            raise ValueError('submit_network returned an invalid result')
        job_id = result.get('job_id')
        if not isinstance(job_id, (str, int)) or not str(job_id):
            raise ValueError('submit_network must return job_id')
        network_id, status = result.get('network_id'), result.get('status')
        task.action_request_id = request_id
        kind = '简化路网' if parameters.get('network_type') == 'simplified' else '真实路网'
        text = f"已提交{kind}生成任务，正在处理，请稍等。"
        obj = FocusedObject(type='job', id=str(job_id), title=f'{kind}生成任务',
                            attributes={'network_id': network_id, 'status': status})
        return ActionResult(messages=[BotMessage(text=text, object=obj)])
