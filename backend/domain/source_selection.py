"""Resolve recent, explicit source selections within the current session."""
import re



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
    refs = turn.user_message.attachments
    if len(refs) == 1 and not turn.user_message.text and refs[0]['resource_id'] == focus.id:
        return focus
    return None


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


def initial_sources(state, spec):
    """Called only when creating a task, never when restoring or continuing one."""
    if 'source_network' not in spec.resources or not state.pending_turn:
        return {}
    message = state.pending_turn.user_message
    text = message.text or ''
    # An explicit recent-result reference may accompany an unrelated attachment (e.g. an OD CSV).
    if not CHANGE.search(text):
        match = re.search(r'(?:刚才?|上次)(?:完成|下载|生成|修改)(?:好|完)?的(车流|路网)', text)
        if match:
            kind = 'network' if match[1]=='路网' else 'demand'
            role = 'source_'+kind
            if role in spec.resources and not any(role in a.get('candidate_roles',[]) for a in message.attachments or []):
                for turn in reversed(state.current_session().turns):
                    for result in reversed(turn.notifications):
                        resource = (result.interaction or {}).get('produced',{}).get(kind)
                        if resource:
                            return {kind+'_id':resource}
    if message.attachments:
        return {}
    if state.paused_tasks and not CHANGE.search(text):
        net, demand = _reuse(text)
        parent = state.paused_tasks[-1]
        selections = {kind+'_id':parent.slots[kind+'_id'] for kind, requested
                      in [('network',net),('demand',demand)]
                      if requested and 'source_'+kind in spec.resources
                      and kind+'_id' in parent.slots and 'source_'+kind in parent.resources}
        if selections:
            return selections
    focus = recent_selection(state)
    if not focus or CHANGE.search(state.pending_turn.user_message.text or ''):
        return {}
    net, demand = _focus_ids(focus, pair='source_demand' in spec.resources)
    slots = {}
    if 'source_demand' in spec.resources and demand:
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
