"""Validate staged attachments and local paths against the chosen business role."""
import asyncio
import hashlib
from backend.domain.validation import InputError
from backend.infrastructure.logging import logger


async def register_files(manager, state, control, parts, *, origin=None, rejected=None, planner=None, note=""):
    """One validation and import path for browser files and authorized local files."""
    try:
        return await _import_files(manager, state, control, parts, origin, rejected, planner, note)
    except InputError:
        raise
    except ValueError as exc:
        kind = control['resource_type']
        role = control.get('role') or {'network': 'source_network', 'demand_pair': 'source_demand'}.get(kind, kind)
        raise InputError('E09', 'invalid_content', [role], str(exc), evidence={'role':role}) from exc


async def _import_files(manager, state, control, parts, origin, rejected, planner, note):
    owner, sid, task = state.user_id, state.current_session_id, state.active_task
    store = manager.upload_store
    kind = control['resource_type']
    data, name = parts[0]
    if kind == 'network':
        kwargs = {'origin':origin} if origin else {}
        return [await manager.import_network(owner, sid, data, name, **kwargs)]
    if kind == 'demand_pair':
        networks = [(data, name) for data, name in parts if name.lower().endswith('.net.xml')]
        demands = [(data, name) for data, name in parts if name.lower().endswith('.rou.xml')]
        if len(networks) + len(demands) != len(parts) or len(networks) > 1 or len(demands) > 1:
            raise InputError('E08', 'invalid_pair', ['source_network', 'source_demand'], '请提供一份 .net.xml 路网和一份 .rou.xml 车流，也可分别提供。')
        records = []
        for role, group in (('source_network', networks), ('source_demand', demands)):
            if not group:
                continue
            if role == 'source_network':
                records.extend(await register_files(
                    manager, state, {'resource_type': 'network'}, group, origin=origin
                ))
            else:
                records.append(await asyncio.to_thread(
                    store.create_input, owner, sid, task.task_id, role, *group[0], origin=origin
                ))
        return records
    from backend.agent.tools.column_mapping import propose_mappings
    proposals = await propose_mappings(planner, parts, control, note)
    if kind == 'demand_input':
        from backend.uploads.traffic_inputs import partition_inputs
        accepted, errors = await asyncio.to_thread(partition_inputs, parts, control['roles'], proposals=proposals)
        if errors:
            reason = '未接收以下文件：' + '、'.join(map(str, errors))
            first = errors[0].issue
            problem = InputError(first['category'], first['detail_code'], first['affected_fields'],
                                 reason, evidence=first['evidence'], action=first['recommended_action'])
            if not accepted or rejected is None:
                raise problem
            rejected[kind] = problem
            logger.warning('[文件校验] 已保留可识别的 {} 份车流输入，{}', len(accepted), reason)
        return [await asyncio.to_thread(store.create_input, owner, sid, task.task_id, role, body, title,
                                        proposed=proposals.get(hashlib.sha256(body).hexdigest()))
                for role, (body, title) in accepted.items()]
    return [await asyncio.to_thread(store.create, owner, data, name, task.task_id, session_id=sid,
                                   proposed=proposals.get(hashlib.sha256(data).hexdigest()))]
