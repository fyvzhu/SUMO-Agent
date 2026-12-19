"""Resolve untrusted object ids and bind verified resources to declared task roles."""

import asyncio
from backend.domain.resources import ResourceRef, resource_aliases
from backend.domain.messages import BotMessage, FocusedObject
from backend.infrastructure.logging import logger
from backend.skill_runtime.operation_labels import field_name
from backend.task.flow.uploads import FILE_MODES, upload_control


async def resolve_object(manager, state, obj):
    scope = dict(session_id=state.current_session_id)
    identifier, kind = obj.id, obj.type
    if kind == 'region_input':
        record = await asyncio.to_thread(manager.upload_store.get_region, state.user_id, identifier,
                                         state.current_session_id)
        control = upload_control(state)
        if not control or control['role'] not in record['available_modes']:
            raise ValueError('请先选择匹配的路网区域文件模式。')
        return record, control['role']
    if kind == 'upload':
        control = upload_control(state)
        if not control or obj.attributes.get('task_id') != control['task_id']:
            raise ValueError('上传按钮已失效，请使用当前任务消息下的上传按钮。')
        if control['resource_type'] in FILE_MODES:
            record = await asyncio.to_thread(
                manager.upload_store.get, state.user_id, identifier, state.active_task.task_id
            )
            if control['role'] not in record['available_modes']:
                raise ValueError('文件类型不适用于当前区域模式，请更换文件或区域模式。')
            return record, control['role']
        kind = control['resource_type']
        if kind == 'demand_pair':
            # Pair uploads are registered NET first, followed by at most one ROU.
            record = await manager.get_network(state.user_id, identifier, **scope)
            if record:
                if record.get('parameters', {}).get('network_type') != 'uploaded':
                    raise ValueError('请选择当前任务上传的路网。')
                return record, 'network'
            kind = 'demand_input'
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


def bind(engine, state, record, kind, role):
    task = state.active_task
    handler = engine.task_handler
    flow = handler.flows.get_flow_by_id(task.flow_id)
    if flow.resources.get(role) != kind or (
        record.get('type') == 'demand_input' and record.get('role') != role
    ):
        raise ValueError('当前任务不接受该文件。')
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
        task.slots.pop('zone_ids', None)
        updates = {
            'network_type': 'real',
            'area_mode': kind,
            'upload_id': ref.resource_id,
            'bbox': record['bbox'],
        }
    else:
        updates = {'inputs': {role: ref.resource_id}}
    policy = handler.processor.policies.get(flow)
    if policy:
        policy.apply_updates(state, flow, updates, handler.processor, handler.flows)
    else:
        task.slots[task.interaction.get('slot', role)] = ref.resource_id
        task.interaction = {}
    task.resources[role] = ref.to_dict()
    task.waiting_job.clear()
    logger.info('[资源绑定] 已校验文件归属及版本，将{}绑定至当前任务。', field_name(role) or '所选资源')


async def handle_resource(engine, state, message):
    obj, task = message.object, state.active_task
    if not obj or not engine.job_manager:
        return [BotMessage(text='当前未配置资源服务。')]
    try:
        record, kind = await resolve_object(engine.job_manager, state, obj)
        if not record or record.get('id') != obj.id:
            raise ValueError('资源不可用')
    except (ValueError, KeyError, PermissionError) as exc:
        if obj.type == 'upload':
            raise
        if obj.type == 'region_input':
            return [BotMessage(text='请在当前会话的路网生成任务中，选择与文件匹配的区域方式后再发送。')]
        logger.warning('资源校验失败 type={} reason={}', obj.type, exc)
        return [BotMessage(text='找不到此对象，或你无权访问。')]
    name = record.get('filename') or record.get('name') or ('任务' if kind == 'job' else '路网')
    verified = FocusedObject(
        id=obj.id,
        type=record.get('type', kind),
        title=name,
        attributes={k: record[k] for k in ('job_id', 'network_id', 'status', 'role') if k in record},
    )
    if kind == 'demand':
        # A generated ROU's inventory network_id is its own resource id.
        verified.attributes.pop('network_id', None)
        if parent := record.get('parameters', {}).get('parent_network_id'):
            verified.attributes['parent_network_id'] = parent
    if not task or kind == 'job':
        if not task and kind in {'network', 'demand'}:
            from .demand_sources import pair_selection

            pair_selection(state, verified)
        state.set_focused_object(verified)
        return [BotMessage(text=f'已选择“{name}”。您希望如何使用它？', object=verified)]
    flow = engine.task_handler.flows.get_flow_by_id(task.flow_id)
    role = task.interaction.get('role')
    if flow.resources.get(role) != kind:
        roles = [key for key, value in flow.resources.items() if value == kind]
        if 'comparison_network' in roles and task.slots.get('query_action') != 'compare':
            roles.remove('comparison_network')
        if len(roles) != 1:
            return [
                BotMessage(text='请先明确要替换的文件角色。' if roles else '当前任务不需要该类型的资源。')
            ]
        role = roles[0]
    try:
        bind(engine, state, record, kind, role)
        if obj.type == 'upload':
            for identifier in obj.attributes.get('input_ids', ()):
                extra = await asyncio.to_thread(
                    engine.job_manager.upload_store.get_input,
                    state.user_id,
                    identifier,
                    state.current_session_id,
                )
                bind(engine, state, extra, input_kind(extra), extra['role'])
                name += '、' + extra['name']
    except ValueError as exc:
        if obj.type == 'upload':
            raise
        return [BotMessage(text=str(exc))]
    if kind == 'network' and role == 'source_network' and 'source_demand' not in flow.resources:
        state.set_focused_object(verified)
    if kind in FILE_MODES:
        text = (
            f"已解析文件 {name}，共 {record['feature_count']} 条记录；"
            f"范围为 WGS84 外包矩形 {record['bbox']}（不表示精确裁剪）。"
        )
    elif kind == 'network' and obj.type == 'upload' and obj.attributes.get('input_ids'):
        text = f'已选择路网和车流文件“{name}”。'
    elif kind == 'network':
        text = f'已选择路网“{name}”。'
    else:
        text = (
            f"已接收{name}，共{record['records']}条记录。"
            if 'records' in record and not obj.attributes.get('input_ids')
            else f'已选择输入资源：{name}'
        )
    commands = []
    if obj.type == 'upload' and (rejected := obj.attributes.get('rejected')):
        from backend.task.command.models import SetSlotsCommand

        failed = next(iter(rejected))
        if failed == 'demand_input':
            text += '\n' + rejected[failed]
        else:
            text += f'\n{field_name(failed)}未通过校验。{rejected[failed]}'
            commands.append(SetSlotsCommand(command='set_slots', slots={'upload_role': failed}))
    return [
        BotMessage(text=text, object=verified if kind == 'network' else None),
        *await engine.task_handler.handle(state, commands=commands),
    ]


async def cancel_running(manager, state):
    if not manager or not hasattr(manager, 'list_jobs'):
        return [BotMessage(text='当前没有正在执行的任务。')]
    jobs = await manager.list_jobs(state.user_id, session_id=state.current_session_id)
    pending = [job for job in jobs if job['status'] in {'PENDING', 'RUNNING'}]
    message = state.pending_turn.user_message.text.strip()
    if message.startswith('取消生成 '):
        pending = [job for job in pending if job['id'] == message[5:].strip()]
    if not pending:
        return [BotMessage(text='当前没有正在执行的任务。')]
    if len(pending) > 1:
        return [
            BotMessage(
                text='当前有多个任务，请回复“取消生成 任务编号”。\\n' + '\\n'.join(j['id'] for j in pending)
            )
        ]
    try:
        await manager.cancel_job(state.user_id, pending[0]['id'], session_id=state.current_session_id)
    except ValueError:
        return [BotMessage(text='任务已结束，无法取消。')]
    logger.bind(job_id=pending[0]['id']).debug('[任务取消] 已处理用户的取消指令。')
    return [BotMessage(text='已取消正在执行的任务。')]
