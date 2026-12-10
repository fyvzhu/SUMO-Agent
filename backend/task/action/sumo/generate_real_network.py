from backend.domain.messages import BotMessage, FocusedObject
from backend.task.action.base import Action, ActionResult
from backend.task.flow.parameters import (normalized_parameters, fingerprint,
    explicit_confirmation, awaiting_confirmation, parameter_model)


class PrepareNetworkSummary(Action):
    name = 'action_prepare_network_summary'

    async def run(self, state, action_kwargs):
        task = state.active_task
        task.slots.setdefault('vehicle_classes', ['passenger'])
        task.slots.setdefault('tls_type', 'static')
        task.slots.setdefault('include_pedestrians', False)
        task.slots.setdefault('network_name', 'real_network')
        model = parameter_model(task.slots)
        missing = model.required_missing()
        if missing:
            raise ValueError(f'Missing required network parameters: {missing}')
        task.slots.pop('user_confirmation', None)
        task.slots['summary'] = model.summary() + f'；名称 {model.network_name or "real_network"}'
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
        return ActionResult(messages=[BotMessage(text='已取消真实路网生成。')])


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
        result = self.job_manager.submit_network(owner_id=state.sender_id,
            parameters=parameters, request_id=request_id)
        if hasattr(result, '__await__'):
            result = await result
        if not isinstance(result, dict):
            raise ValueError('submit_network returned an invalid result')
        job_id = result.get('job_id')
        if not isinstance(job_id, (str, int)) or not str(job_id):
            raise ValueError('submit_network must return job_id')
        network_id, status = result.get('network_id'), result.get('status')
        task.action_request_id = request_id
        text = f"已提交真实路网生成任务（任务 {job_id}），当前状态：{status or 'queued'}；这不是生成完成通知。"
        obj = FocusedObject(type='job', id=str(job_id), title='真实路网生成任务',
                            attributes={'network_id': network_id, 'status': status})
        return ActionResult(messages=[BotMessage(text=text, object=obj)])
