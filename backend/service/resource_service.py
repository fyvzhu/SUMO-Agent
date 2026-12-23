"""Resolve untrusted object ids and bind verified resources to declared task roles."""

import asyncio
from backend.domain.resources import ResourceRef, record_binding, resource_aliases
from backend.infrastructure.logging import logger
from backend.domain.validation import InputError
from backend.skill_runtime.operation_labels import field_name
FILE_MODES = frozenset({'polygon', 'od_extent', 'taz_extent'})


async def resolve_object(manager, state, obj):
    scope = dict(session_id=state.current_session_id)
    identifier, kind = obj.id, obj.type
    if kind == 'region_input':
        record = await asyncio.to_thread(manager.upload_store.get_region, state.user_id, identifier,
                                         state.current_session_id)
        return record, kind
    if kind == 'job':
        return await manager.get_job(owner_id=state.user_id, job_id=identifier, **scope), kind
    if kind == 'demand_input':
        record = await asyncio.to_thread(
            manager.upload_store.get_input, state.user_id, identifier, state.current_session_id
        )
        return record, input_kind(record)
    if kind not in {'network', 'demand'}:
        raise ValueError('未知资源类型')
    record = await manager.get_network(owner_id=state.user_id, network_id=identifier, **scope)
    if record:
        actual = 'demand' if record.get('parameters', {}).get('network_type') == 'traffic' else 'network'
        if actual != kind:
            raise ValueError('资源类型不匹配')
    return record, kind


def input_kind(record):
    return 'demand' if record['role'] in {'route_pool', 'source_demand'} else record['role']


def bind(state, record, kind, role):
    from backend.skill_runtime.registry import task_spec
    task = state.active_task
    spec = task_spec(task.kind)
    if record.get('session_id') and record['session_id'] != state.current_session_id:
        raise ValueError('资源不属于当前会话。')
    if kind in FILE_MODES and kind not in record.get('available_modes', ()):
        raise InputError('E08','unexpected_region',[role],'文件与当前区域用途不匹配。')
    if spec.resources.get(role) != kind or (
        record.get('type') == 'demand_input' and record.get('role') != role
    ):
        raise InputError('E08','unexpected_role',[role],'当前任务不接受该文件。')
    ref = ResourceRef.from_record(record, kind, state.current_session_id)
    if kind == 'network':
        if role == 'comparison_network':
            if ref.resource_id == task.slots.get('network_id'):
                raise ValueError('请选择不同的路网进行对比。')
            updates = {'other_network_id': ref.resource_id}
        else:
            aliases = resource_aliases(record)
            previous = (
                task.slots.get('network_reference')
                or task.slots.get('network_id')
                or task.slots.get('network_name')
            )
            if previous in aliases:
                task.slots['network_id'] = ref.resource_id
            task.slots.pop('network_reference', None)
            task.slots.pop('network_name', None)
            updates = {'network_id': ref.resource_id}
    elif role == 'source_demand':
        updates = {'demand_id': ref.resource_id}
    elif kind in FILE_MODES:
        task.slots['_upload_descriptor'] = record
        updates = {
            'network_type': 'real',
            'area_mode': kind,
            'upload_id': ref.resource_id,
            'bbox': record['bbox'],
        }
    else:
        updates = {'inputs': {role: ref.resource_id}}
    spec.rules.apply_updates(state, spec, updates)
    if kind not in FILE_MODES:
        record_binding(task, role, record, kind, state.current_session_id)
    task.waiting_job.clear()
    logger.info('[资源绑定] 已校验文件归属及版本，将{}绑定至当前任务。', field_name(role) or '所选资源')
