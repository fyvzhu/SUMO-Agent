"""Resolve references from explicit inputs, the current session or a typed prompt."""

from backend.domain.resources import ResourceRef
from backend.infrastructure.logging import logger
from .interaction import ask


async def resolve_network(state, manager, role='source_network'):
    task = state.active_task
    slots = task.slots
    secondary = role == 'comparison_network'
    choose_network = task.flow_id == 'traffic_generation'
    slot = 'other_network_id' if secondary else 'network_id'
    reference = slots.get(slot)
    if not secondary:
        reference = slots.get('network_reference') or reference or slots.get('network_name')
        if not choose_network and not reference and state.focused_object and state.focused_object.type == 'network':
            reference = state.focused_object.id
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
    if len(matches) == 1 and (reference or not (secondary or choose_network)):
        row = matches[0]
        if not secondary:
            slots['_network_aliases'] = [
                v
                for v in (
                    row['id'],
                    row.get('filename'),
                    row.get('name'),
                    row.get('parameters', {}).get('network_name'),
                )
                if v
            ]
            slots.pop('network_reference', None)
            slots.pop('network_name', None)
        slots[slot] = row['id']
        task.resources[role] = ResourceRef.from_record(row, 'network', state.current_session_id).to_dict()
        return row
    text = '请选择要对比的另一个路网' if secondary else '请选择需要操作的路网'
    if choose_network:
        text = '请选择本次生成车流使用的路网，或上传其他路网'
    if slots.get('upload_role') == role:
        text = '请提供新的对比路网' if secondary else '请提供要使用的路网'
    elif reference and len(matches) > 1:
        text = f'找到多个同名路网“{reference}”，请选择其中一个'
    elif reference and not matches:
        text = f'未找到当前会话中的路网“{reference}”，请重新选择路网'
    elif not matches and not secondary:
        text = '当前没有可用路网，请提供路网'
    if choose_network:
        logger.info('[路网选择] 本次车流生成尚未绑定路网，已提供 {} 个候选和路网上传入口。', len(matches))
    items = [
        {'label': f"{n.get('filename') or n.get('name') or '路网'}（{n['id']}）", 'updates': {slot: n['id']}}
        for n in matches
    ]
    ask(
        task,
        text + '（.net.xml）。',
        role=role,
        items=items,
        resource_type='network',
    )
    return None
