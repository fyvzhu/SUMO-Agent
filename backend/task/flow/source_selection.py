"""Ground planner source hints in this turn. Server-side uploads and menu choices bypass the planner."""
import re

from backend.infrastructure.logging import logger
from backend.task.command.models import SetSlotsCommand, StartFlowCommand

NETWORK_KEYS = ('network_id', 'network_reference', 'network_name')
DEMAND_KEYS = ('demand_id', 'demand_reference')
REFERENCE = r'(?:这份|这个|这张|该|当前|刚才|上次|上一份|之前|原来|现有|同一份)(?:的)?'
CHANGE = re.compile(r'更换|换一|换个|换另|新上传|另[一外]|其他|不要|不用|别用|不再|重新选择')


def recent_selection(state):
    """Only a standalone, acknowledged sidebar send is an input for the next task."""
    session = state.current_session()
    focus = state.focused_object
    if not focus or not session or not session.turns:
        return None
    turn = session.turns[-1]
    obj = turn.user_message.object
    if not obj or obj.type == 'upload' or obj.id != focus.id or len(turn.bot_messages) != 1:
        return None
    reply = turn.bot_messages[0].object
    return focus if reply and reply.id == focus.id else None


def _focus_ids(focus, *, pair):
    if focus and focus.type == 'network':
        return focus.id, focus.attributes.get('demand_id')
    if focus and (focus.type == 'demand' or focus.attributes.get('role') == 'source_demand'):
        # For a pair, hydrate_sources resolves the registered parent after selecting the ROU.
        # Only a separately chosen NET should survive replacement of that ROU.
        net = focus.attributes.get('network_id')
        if not pair and not net:
            net = focus.attributes.get('parent_network_id')
        return net, focus.id
    return None, None


def _reuse(text):
    """A network-only reference never authorizes reusing an old ROU."""
    if CHANGE.search(text):
        return False, False
    sources = re.findall(
        rf'(?:{REFERENCE}|沿用)\s*(路网|车流)(?:\s*(?:和|与|及|、|\+|＋)\s*(路网|车流))?', text
    )
    if sources:
        mentioned = {name for group in sources for name in group}
        return '路网' in mentioned, '车流' in mentioned
    follow = re.search(r'沿用|继续查看|继续查|接着查', text)
    return bool(follow), bool(follow)


def _literal(text, value):
    return isinstance(value, str) and bool(value.strip()) and re.search(
        r'(?<![a-zA-Z0-9_.-])' + re.escape(value.strip()) + r'(?![a-zA-Z0-9_.-])', text
    )


def ground_sources(state, flow, commands):
    """Filter only LLM-proposed references. Keep the task's existing verified slots untouched."""
    if not flow or 'source_network' not in flow.resources:
        return commands
    text = state.pending_turn.user_message.text or ''
    pair = 'source_demand' in flow.resources
    fields = {*NETWORK_KEYS, 'other_network_id'}
    if pair:
        fields.update(DEMAND_KEYS)
    result, supplied = [], {}
    for command in commands:
        if not isinstance(command, SetSlotsCommand):
            result.append(command)
            continue
        values = dict(command.slots)
        for key in fields.intersection(values):
            if not _literal(text, values[key]) or re.fullmatch(REFERENCE + '(路网|车流)', values[key]):
                values.pop(key)
        if 'inputs' in values:
            values['inputs'] = {k: v for k, v in values['inputs'].items() if _literal(text, v)}
            if not values['inputs']:
                values.pop('inputs')
        task = state.active_task
        if task and task.interaction.get('kind') == 'resource' and 'selection_index' in values:
            if not _literal(text, str(values['selection_index'])):
                values.pop('selection_index')
        if values != command.slots:
            logger.info('[资源选择] 已忽略本轮未指定的规划资源，保留当前任务已核验的选择。')
        if values:
            supplied.update(values)
            result.append(SetSlotsCommand('set_slots', values))

    if not any(isinstance(c, (StartFlowCommand, SetSlotsCommand)) for c in commands):
        return result
    use_net, use_demand = _reuse(text)
    net, demand = _focus_ids(state.focused_object, pair=pair and use_demand and not use_net)
    task = state.active_task
    if task and task.flow_id == flow.id and not any(
        isinstance(c, StartFlowCommand) and c.new_task for c in commands
    ):
        supplied = {**task.slots, **supplied}
    selected = {}
    if pair and use_demand and demand and supplied.keys().isdisjoint(DEMAND_KEYS):
        if supplied.get('upload_role') != 'source_demand':
            selected['demand_id'] = demand
    if net and (use_net or selected) and supplied.keys().isdisjoint(NETWORK_KEYS):
        if supplied.get('upload_role') != 'source_network':
            selected['network_id'] = net
    if selected:
        result.append(SetSlotsCommand('set_slots', selected))
    return result


def initial_sources(state, flow):
    """Called only when creating a task, never when restoring or continuing one."""
    if 'source_network' not in flow.resources or not state.pending_turn:
        return {}
    focus = recent_selection(state)
    if not focus or CHANGE.search(state.pending_turn.user_message.text or ''):
        return {}
    net, demand = _focus_ids(focus, pair='source_demand' in flow.resources)
    slots = {}
    if 'source_demand' in flow.resources and demand:
        slots['demand_id'] = demand
    if net:
        slots['network_id'] = net
    return slots


def reset_changed_network(task, updates):
    """Clear the resolved network once. Each policy clears its own dependent fields."""
    slots = task.slots
    reference = next((updates[k] for k in NETWORK_KEYS if k in updates), None)
    if not reference:
        return False
    if slots.get('upload_role') == 'source_network':
        slots.pop('upload_role')
    previous = next((slots[k] for k in NETWORK_KEYS if k in slots), None)
    if not previous or previous == reference or reference in slots.get('_network_aliases', ()):
        return False
    task.resources.pop('source_network', None)
    for key in (*NETWORK_KEYS, '_network_aliases'):
        slots.pop(key, None)
    return True
