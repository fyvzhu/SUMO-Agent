"""Parse explicit file references locally. Model output never grants filesystem access."""

import asyncio
import copy
import json
import os
import re
from pathlib import Path

from sqlalchemy import select
from backend.config.config import settings
from backend.domain.messages import BotMessage
from backend.infrastructure.logging import logger
from backend.model.network_record import NetworkRecord
from backend.simulation.resources import owner_key
from backend.skill_runtime.traffic_models import allowed_roles
from backend.task.command.models import SetSlotsCommand, StartFlowCommand
from backend.task.flow.uploads import FILE_MODES
from backend.uploads.parsing import upload_limit
from .resource_service import bind, input_kind, cancel_running
from .upload_service import register_files

_START = r'[a-zA-Z]:[\\/]' if os.name == 'nt' else r'(?<![\w:/])/(?!/)'
_END = r'[，,；;。\n\r、"“”<>|?*]'
_PATH = re.compile(
    _START
    + r'(?:(?!'
    + _END
    + r').)+?(?=\.(?:xml|csv|geojson|json|zip)(?:\s|[^\x00-\x7f]|$|[,;"<>])|'
    + _END
    + r'|(?:并且|并|然后)确认(?:提交|执行)(?:当前)?任务[。！!]?\s*$'
    + r'|\s+(?=(?:[A-Za-z]:[\\/]|/|输出到|保存到))|$)(?:\.(?:xml|csv|geojson|json|zip))?',
    re.I,
)
_EXTENSIONS = ('.net.xml', '.csv', '.xml', '.geojson', '.json', '.zip')
_OUTPUT = re.compile(
    r'(?:输出|保存|存放|存储|放到|写入|目录|文件夹)(?:文件)?(?:路径|目录|文件夹)?(?:指定)?(?:到|至|为|是|在)?[：:=\s“"]*$'
)


class PathInputError(ValueError):
    pass


def split_paths(text):
    """Keep original spelling, including spaces. Only classify literal paths in this turn."""
    files, folders = [], []
    matches = list(_PATH.finditer(text))
    for m in matches:
        value = m.group().strip()
        if not Path(value).is_absolute():
            continue
        if _OUTPUT.search(text[: m.start()]) and not value.lower().endswith(_EXTENSIONS):
            folders.append(value)
        elif value.lower().endswith(_EXTENSIONS) or Path(value).suffix:
            files.append(value)
        else:
            folders.append(value)
    residual = _PATH.sub('', text).strip(' ，,；;。\n\r、"“”')
    return files, folders, residual


def checked_input(raw):
    """Open regular, bounded, non-linked files inside configured shared input folders."""
    path = Path(raw)
    if (
        not path.is_absolute()
        or '..' in path.parts
        or str(path).startswith('\\\\')
        or ':' in str(path)[len(path.anchor) :]
    ):
        raise PathInputError('请提供允许访问的本地文件绝对路径。')
    if not path.name.lower().endswith(_EXTENSIONS):
        raise PathInputError('该文件格式不受支持，请核对文件类型。')
    resolved = path.resolve()
    protected = (settings.output_root, settings.upload_root, settings.log_dir)
    if (
        resolved != path
        or not any(resolved.is_relative_to(d) for d in settings.input_directories)
        or any(resolved.is_relative_to(d.resolve()) for d in protected)
    ):
        raise PathInputError(
            '文件不在允许读取的输入目录中。请使用“上传相关文件”，或将文件放到 '
            + str(settings.input_directories[0])
            + '。'
        )
    if not resolved.is_file() or resolved.stat().st_nlink != 1:
        raise PathInputError('找不到可读取的普通文件，请核对路径或直接上传。')
    limit = upload_limit(path.name)
    with resolved.open('rb') as stream:
        data = stream.read(limit + 1)
    if not data or len(data) > limit:
        raise PathInputError('输入文件为空或超过大小限制。')
    return resolved, data


async def registered(manager, state, path):
    """Resolve managed output before considering import. Never re-import another session's artifact."""
    if not path.is_absolute() or '..' in path.parts or str(path).startswith('\\\\'):
        raise PathInputError('请提供本地绝对路径。')
    key = owner_key(state.user_id)
    async with manager.session_factory() as session:
        rows = (
            await session.scalars(select(NetworkRecord).where(NetworkRecord.output_dir == str(path.parent)))
        ).all()
        for row in rows:
            files = json.loads(row.artifacts_json)
            if not any(Path(name) == Path(path.name) for name in files.values() if isinstance(name, str)):
                continue
            if (
                row.owner_id != key
                or json.loads(row.parameters_json).get('session_id') != state.current_session_id
            ):
                raise PathInputError('当前会话无权使用该文件。')
            kind = next(
                (k for k in ('network', 'routes') if files.get(k) and Path(files[k]) == Path(path.name)), None
            )
            if not kind or row.status != 'SUCCESS':
                raise PathInputError('此资源不可作为输入文件。')
            record_id = row.id
            break
        else:
            return None
    resolved = await manager.artifact(state.user_id, record_id, kind, session_id=state.current_session_id)
    if not resolved or resolved != path:
        raise PathInputError('原资源已不可用，请重新选择。')
    return await manager.get_network(state.user_id, record_id, session_id=state.current_session_id)


async def _bind_pair_paths(engine, state, files):
    """Keep a valid half of a pair when the other local path cannot be read or imported."""
    paths = {}
    for raw in files:
        kind = 'network' if raw.lower().endswith('.net.xml') else 'demand'
        if kind in paths or kind == 'demand' and not raw.lower().endswith('.rou.xml'):
            raise PathInputError('请分别提供一份 .net.xml 路网和一份 .rou.xml 车流。')
        paths[kind] = Path(raw)
    manager = engine.job_manager
    errors, names, size = {}, [], 0
    for kind, path in paths.items():
        role = 'source_' + kind
        try:
            record = await registered(manager, state, path)
            if record is None:
                path, data = await asyncio.to_thread(checked_input, str(path))
                size += len(data)
                if size > 64 * 1024 * 1024:
                    raise PathInputError('输入文件合计不能超过 64 MiB。')
                (record,) = await register_files(
                    manager, state, {'resource_type': 'demand_pair'}, [(data, path.name)], origin=path
                )
            elif record['type'] != kind:
                raise PathInputError('文件类型与资源记录不匹配。')
            bind(engine, state, record, kind, role)
            names.append(record['filename'])
        except (ValueError, OSError) as exc:
            errors[role] = str(exc) if isinstance(exc, ValueError) else '文件不可访问，请核对路径。'
            logger.warning('[路径解析] 无法绑定 {}，原因 {}', role, errors[role][:180])
    if errors:
        handler = engine.task_handler
        command = SetSlotsCommand(command='set_slots', slots={'upload_role': next(iter(errors))})
        handler.processor.run(state, [command], handler.flows)
    if names:
        logger.info('[路径解析] 已校验并绑定 {} 个路网或车流文件。', len(names))
    text = '已校验并使用文件：' + '、'.join(names) + '。' if names else ''
    return BotMessage(text=text + ' '.join(errors.values()))


async def bind_paths(engine, state, files):
    task, manager = state.active_task, engine.job_manager
    flow = engine.task_handler.flows.get_flow_by_id(task.flow_id)
    if not manager or not flow.resources or len(files) > 4:
        raise PathInputError('请核对当前任务所需的输入文件，每次最多提供 4 个文件。')
    if 'source_demand' in flow.resources:
        return await _bind_pair_paths(engine, state, files)
    networks, parts, routes = [], [], []
    size = 0
    for raw in files:
        path = Path(raw)
        record = await registered(manager, state, path)
        if record:
            if record['type'] == 'network':
                networks.append((record, None))
            else:
                routes.append(record)
            continue
        path, data = await asyncio.to_thread(checked_input, raw)
        size += len(data)
        if size > 64 * 1024 * 1024:
            raise PathInputError('输入文件合计不能超过 64 MiB。')
        name = manager.upload_store._name(path.name)
        if name.lower().endswith('.net.xml'):
            networks.append((None, (path, data, name)))
        else:
            parts.append((data, name))

    roles = ['source_network']
    if task.slots.get('query_action') == 'compare' and 'comparison_network' in flow.resources:
        roles.append('comparison_network')
        if len(networks) == 1 and (
            task.interaction.get('role') == 'comparison_network'
            or task.slots.get('upload_role') == 'comparison_network'
            or task.slots.get('network_id')
        ):
            roles = roles[1:]
    if networks and (len(networks) > len(roles) or 'source_network' not in flow.resources):
        raise PathInputError('路网文件数量与当前任务不匹配。')
    if len(routes) > 1 or routes and 'route_pool' not in flow.resources:
        raise PathInputError('当前任务不接受该车流文件。')
    bound = []
    rejected = {}
    for role, (record, local) in zip(roles, networks):
        if local:
            path, data, name = local
            (record,) = await register_files(
                manager, state, {'resource_type': 'network'}, [(data, name)], origin=path
            )
        bind(engine, state, record, 'network', role)
        bound.append(record['filename'])
    if parts:
        mode = task.slots.get('area_mode')
        if mode in FILE_MODES and mode in flow.resources:
            if len(parts) != 1:
                raise PathInputError('当前区域只需要一份文件。')
            (record,) = await register_files(manager, state, {'resource_type': mode}, parts)
            if mode not in record['available_modes']:
                raise PathInputError('文件与当前区域类型不匹配。')
            bind(engine, state, record, mode, mode)
            bound.append(record['name'])
        else:
            allowed = allowed_roles(task.slots.get('method')).intersection(flow.resources)
            if not allowed:
                raise PathInputError('请先明确文件的用途或选择对应的区域方式。')
            control = dict(
                resource_type='demand_input',
                roles=allowed,
                role=task.interaction.get('role') or sorted(allowed)[0],
            )
            records = await register_files(manager, state, control, parts, rejected=rejected)
            if routes and any(r['role'] == 'route_pool' for r in records):
                raise PathInputError('请只提供一份候选路线池。')
            for r in records:
                bind(engine, state, r, input_kind(r), r['role'])
                bound.append(r['name'])
    for record in routes:
        bind(engine, state, record, 'demand', 'route_pool')
        bound.append(record['filename'])
    logger.info('[路径解析] 已校验并绑定 {} 个本地输入文件，继续检查任务参数。', len(bound))
    notice = '\n' + rejected['demand_input'] if rejected else ''
    return BotMessage(text='已校验并使用文件：' + '、'.join(bound) + '。' + notice)


async def handle_direct_reply(engine, state, paths):
    text = (state.pending_turn.user_message.text or '').strip()
    if (
        text.startswith('取消生成 ')
        or text in {'取消生成', '取消正在执行的任务', '停止生成'}
        or not state.active_task
        and text in {'取消', '取消任务'}
    ):
        return await cancel_running(engine.job_manager, state)
    files, folders, remaining = paths
    if not files and not folders:
        return None
    if state.active_task and len(folders) == 1 and not files:
        # Handle only a directory reply. Other edits in the same turn still need planning.
        prefix, _, tail = text.partition(folders[0])
        prefix = prefix.strip(' “"')
        tail = tail.strip(' ，,；;。！!、“”"')
        if (not prefix or re.fullmatch(r'(?:请)?(?:帮我)?' + _OUTPUT.pattern, prefix)) and (
            not tail or re.fullmatch(r'(?:并且|并|然后)?(?:请)?确认(?:提交|执行)?(?:当前)?(?:任务)?', tail)
        ):
            # A directory update invalidates the previous confirmation fingerprint.
            logger.info('[输出目录] 已识别当前任务的目录设置，更新参数后将重新核对，尚未提交。')
            return await run_with_paths(engine, state, [], paths)
    if not remaining or (
        state.active_task
        and remaining
        in {
            '文件路径：',
            '文件路径为',
            '路网文件：',
            '路网文件',
            '文件：',
            '使用文件',
            '使用',
            '路网：',
            '使用路网',
            '车流文件：',
            '车流文件',
            '车流：',
            '使用车流',
        }
    ):
        return await run_with_paths(engine, state, [], paths)
    return None


async def run_with_paths(engine, state, commands, paths):
    files, folders, _ = paths
    handler = engine.task_handler
    if not files and not folders:
        return await handler.handle(state, commands=commands)
    snapshot = copy.deepcopy(
        (state.active_task, state.active_system_task, state.paused_tasks, state.focused_object)
    )
    start_snapshot = None
    try:
        if len(folders) > 1:
            raise PathInputError('请只指定一个输出目录。')
        if any(not isinstance(c, (StartFlowCommand, SetSlotsCommand)) for c in commands):
            raise PathInputError('请单独发送文件路径或目录。')
        cleaned = []
        for command in commands:
            if isinstance(command, SetSlotsCommand):
                values = dict(command.slots)
                if files:
                    for key in ('inputs', 'upload_id', 'upload_role'):
                        values.pop(key, None)
                    if any(f.lower().endswith('.net.xml') for f in files):
                        for key in ('network_id', 'network_reference', 'network_name', 'other_network_id'):
                            values.pop(key, None)
                    if any(f.lower().endswith('.rou.xml') for f in files):
                        values.pop('demand_id', None)
                        values.pop('demand_reference', None)
                values.pop('output_dir', None)
                if not values:
                    continue
                command = SetSlotsCommand(command='set_slots', slots=values)
            cleaned.append(command)
        handler.processor.run(state, cleaned, handler.flows)
        task = state.active_task
        if not task:
            raise PathInputError('请说明希望使用该路径完成什么任务。')
        if folders:
            flow = handler.flows.get_flow_by_id(task.flow_id)
            if not flow.supports_output_dir:
                raise PathInputError('当前任务无需输出目录，请提供所需的文件。')
            handler.processor.run(
                state, [SetSlotsCommand(command='set_slots', slots={'output_dir': folders[0]})], handler.flows
            )
        messages = []
        if files:
            if any(isinstance(c, StartFlowCommand) for c in commands) and not snapshot[0]:
                start_snapshot = copy.deepcopy((state.active_task, state.active_system_task))
            messages.append(await bind_paths(engine, state, files))
            start_snapshot = None
        responses = await handler.handle(state, commands=[])
        if folders and not any((m.interaction or {}).get('kind') == 'confirm' for m in responses):
            messages.append(BotMessage(text='输出目录已设置为 ' + folders[0] + '。'))
        if any(isinstance(c, StartFlowCommand) for c in commands) and len(responses) > 1:
            return [responses[0], *messages, *responses[1:]]
        return messages + responses
    except (ValueError, OSError) as exc:
        state.active_task, state.active_system_task, state.paused_tasks, state.focused_object = snapshot
        logger.warning('文件或路径校验失败 类型={} 原因={}', type(exc).__name__, str(exc)[:180])
        reason = str(exc) if isinstance(exc, ValueError) else '文件不可访问，请检查路径和读写权限。'
        # A failed first local file must leave the user a working upload prompt.
        if start_snapshot and len(files) == 1 and files[0].lower().endswith('.net.xml'):
            started, system = start_snapshot
            flow = handler.flows.get_flow_by_id(started.flow_id)
            if 'source_network' in flow.resources and 'upload_role' in {s.name for s in flow.slots}:
                state.active_task, state.active_system_task = started, system
                started.slots['upload_role'] = 'source_network'
                prompts = await handler.handle(state, commands=[])
                return [*prompts[:-1], BotMessage(text=reason), *prompts[-1:]]
        return [BotMessage(text=reason)]
