"""One durable input request per task. Only its public projection reaches the client."""

from uuid import uuid4

from backend.domain.messages import BotMessage
from backend.infrastructure.logging import logger
from backend.task.action.base import ActionResult
from backend.task.command.models import SetSlotsCommand, CancelFlowCommand, ResumeFlowCommand
from .confirmation import authorize, invalidate_confirmation
from .parameters import explicit_confirmation


def ask(task, text, *, role=None, items=(), kind=None, **attributes):
    task.interaction = dict(
        id=uuid4().hex,
        step_id=task.step_id,
        kind=kind or ('resource' if role else 'choice' if items else 'value'),
        text=text,
        role=role,
        items=list(items),
        **attributes,
    )
    return ActionResult()


def choice_items(slot, choices):
    return [{'label': label, 'updates': {slot: value}} for value, label in choices.items()]


def render(state):
    task = state.active_task
    request = task.interaction
    from .uploads import upload_control
    from .visualization import edit_preview

    labels = [item['label'] for item in request['items']]
    public = {k: request[k] for k in ('id', 'kind', 'role', 'job_id', 'accepts') if request.get(k)}
    public['choices'] = labels
    text = request['text']
    if labels and not request.get('inline'):
        text += '\n' + '\n'.join(f'{i}、{label}' for i, label in enumerate(labels, 1))
    if request['kind'] == 'confirm':
        public.update(
            summary=task.summary,
            directory=task.slots.get('output_dir'),
            supports_output_dir=request['supports_output_dir'],
        )
    control = upload_control(state)
    if control:
        from .uploads import file_guidance
        if request.get('files'):
            public['files'] = request['files']
        text += '\n' + file_guidance(control)
    return BotMessage(text=text, interaction=public, upload=control, visualization=edit_preview(state))


def select(task, index):
    items = task.interaction.get('items', [])
    if not 1 <= index <= len(items):
        raise ValueError('请选择有效编号。')
    return dict(items[index - 1]['updates'])


def reply(state, flow):
    """Handle deterministic replies only within the active interaction."""
    task = state.active_task
    message = state.pending_turn.user_message
    text = (message.text or '').strip()
    if not task:
        if text in {'继续车流生成', '继续生成车流', '恢复车流生成'}:
            target = next((t for t in reversed(state.paused_tasks)
                           if t.flow_id == 'traffic_generation' and t.resume_on_request), None)
            if target:
                return [ResumeFlowCommand(command='resume_flow', flow=target.flow_id, task_id=target.task_id)]
        return None
    req = task.interaction
    if task.action_request_id == message.message_id and task.confirmed_fingerprint:
        return []
    if text in {'取消', '取消任务', '取消当前任务'}:
        return [CancelFlowCommand(command='cancel_flow')]
    if req.get('kind') == 'resource' and explicit_confirmation(text) is True:
        from .uploads import upload_control

        if upload_control(state):
            notice = '请先按提示选择资源或补充文件，本次未提交。\n'
            if not req['text'].startswith(notice):
                req['text'] = notice + req['text']
            req['id'] = uuid4().hex
            logger.info('[资源收集] {} 仍需选择或补充 {}，已重新显示上传入口，本次未提交。', flow.name, req['role'])
            return []
    if 'source_network' in flow.resources and text in {'上传路网', '更换路网', '上传本地路网'}:
        return [SetSlotsCommand(command='set_slots', slots={'upload_role': 'source_network'})]
    if 'source_demand' in flow.resources and text in {'上传车流', '更换车流', '上传本地车流', '更换车流文件'}:
        return [SetSlotsCommand(command='set_slots', slots={'upload_role': 'source_demand'})]
    if flow.supports_output_dir and text in {'使用默认目录', '恢复默认目录'}:
        task.slots.pop('output_dir', None)
        invalidate_confirmation(task)
        task.step_id = flow.start_step().id
        state.end_active_system_task()
        return []
    if task.flow_id == 'traffic_generation' and task.slots.get('method') == 'od_pair':
        if text in {'多组', '多组OD', '多组 OD', '上传CSV', '上传 CSV', '更换CSV', '更换 CSV'}:
            return [SetSlotsCommand(command='set_slots', slots={'upload_role': 'edge_od'})]
        if req.get('kind') == 'confirm' and ('arrival_process' in task.payload or 'traffic_level' in task.payload):
            # Refresh legacy OD confirmations before accepting a submission.
            if explicit_confirmation(text) is True:
                invalidate_confirmation(task)
                task.step_id = 'prepare'
                state.end_active_system_task()
                return []
        if req.get('slot') in {'vehicle_count', 'traffic_level'}:
            from .traffic_policy import od_quantity
            if req.get('slot') == 'traffic_level' and (text in {'1','2','3'} or any(
                text in [item['label'], *item.get('aliases', [])] for item in req.get('items', [])
            )):
                # Never interpret a stale OD menu index as a vehicle count.
                invalidate_confirmation(task)
                task.step_id = 'prepare'
                state.end_active_system_task()
                return []
            quantity = od_quantity(text)
            if quantity:
                return [SetSlotsCommand(command='set_slots', slots=quantity)]
    if req.get('kind') == 'confirm':
        answer = explicit_confirmation(text)
        if answer is False:
            return [CancelFlowCommand(command='cancel_flow')]
        if answer is True:
            if not authorize(state):
                invalidate_confirmation(task)
                task.step_id = flow.start_step().id
            return []
    items = req.get('items', [])
    if items:
        if text.isdecimal() and len(text) < 10:
            if not 1 <= int(text) <= len(items):
                return []
            return [SetSlotsCommand(command='set_slots', slots=select(task, int(text)))]
        for item in items:
            if text == item['label'] or text in item.get('aliases', []):
                return [SetSlotsCommand(command='set_slots', slots=dict(item['updates']))]
    return None
