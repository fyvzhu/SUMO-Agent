"""Resolve references from explicit inputs, the current session or a typed prompt."""

from backend.domain.messages import FocusedObject
from backend.domain.resources import record_binding, resource_aliases
from backend.infrastructure.logging import logger
from backend.domain.interaction import ask, resource_items


async def resolve_network(state, manager, role='source_network'):
    task = state.active_task
    slots = task.slots
    secondary = role == 'comparison_network'
    slot = 'other_network_id' if secondary else 'network_id'
    reference = slots.get(slot)
    if not secondary:
        reference = slots.get('network_reference') or reference or slots.get('network_name')
    scope = dict(session_id=state.current_session_id)
    if slots.get('upload_role') == role:
        reference = None
        matches = []
    elif reference:
        matches = await manager.matching_networks(state.user_id, reference, **scope)
    else:
        matches = await manager.list_networks(state.user_id, **scope)
    if secondary:
        matches = [row for row in matches if row['id'] != slots.get('network_id')]
    if reference and len(matches) == 1:
        row = matches[0]
        if not secondary:
            slots['_network_aliases'] = resource_aliases(row)
            state.set_focused_object(FocusedObject(id=row['id'], type='network',
                                                   title=row.get('filename') or row.get('name') or row['id']))
            slots.pop('network_reference', None)
            slots.pop('network_name', None)
        slots[slot] = row['id']
        record_binding(task, role, row, 'network', state.current_session_id)
        return row
    reason = 'select'
    if slots.get('upload_role') == role:
        reason = 'replace'
    elif reference and len(matches) > 1:
        reason = 'ambiguous'
    elif reference and not matches:
        reason = 'not_found'
    elif not matches:
        reason = 'missing'
    logger.info('[路网选择] {} 等待用户选择 {}，已提供 {} 个候选。', task.kind, role, len(matches))
    ask(
        task,
        '.net.xml', selection=reason,
        role=role,
        items=resource_items(matches, slot),
        resource_type='network',
    )
    return None
