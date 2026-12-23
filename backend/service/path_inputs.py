"""Parse explicit file references locally. Model output never grants filesystem access."""

import asyncio
import json
import os
import re
from pathlib import Path

from sqlalchemy import select
from backend.config.config import settings
from backend.domain.validation import InputError
from backend.infrastructure.logging import logger
from backend.persistence.models.network_record import NetworkRecord
from backend.simulation.resources import owner_key
from backend.skill_runtime.traffic_models import allowed_roles
from backend.skill_runtime.registry import task_spec
from backend.service.resource_service import FILE_MODES
from backend.uploads.parsing import upload_limit
from .resource_service import bind, input_kind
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


class PathInputError(InputError):
    def __init__(self, message):
        super().__init__('E08', 'invalid_path_binding', [], message, action='inspect_resource')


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
            '文件不在允许读取的输入目录中。请用输入框左侧的加号添加附件，或将文件放到 '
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
    from backend.uploads.analysis import verify_read
    verify_read(resolved, data)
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
            bind(state, record, kind, role)
            names.append(record['filename'])
        except (ValueError, OSError) as exc:
            errors[role] = exc if isinstance(exc, InputError) else InputError(
                'E08', 'unavailable_resource', [role], str(exc) if isinstance(exc, ValueError) else '文件不可访问，请核对路径。')
            logger.warning('[路径解析] 无法绑定 {}，原因 {}', role, str(errors[role])[:180])
    if errors:
        state.active_task.slots["upload_role"] = next(iter(errors))
    if names:
        logger.info('[路径解析] 已校验并绑定 {} 个路网或车流文件。', len(names))
    return next(iter(errors.values()), None)


async def bind_paths(engine, state, files):
    task, manager = state.active_task, engine.job_manager
    spec = task_spec(task.kind)
    if not manager or not spec.resources or len(files) > 4:
        raise PathInputError('请核对当前任务所需的输入文件，每次最多提供 4 个文件。')
    if 'source_demand' in spec.resources:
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

    from backend.agent.evidence import user_goal
    planning = dict(planner=engine.agent, note=user_goal(state))
    roles = ['source_network']
    if task.slots.get('query_action') == 'compare' and 'comparison_network' in spec.resources:
        roles.append('comparison_network')
        if len(networks) == 1 and (
            task.interaction.get('role') == 'comparison_network'
            or task.slots.get('upload_role') == 'comparison_network'
            or task.slots.get('network_id')
        ):
            roles = roles[1:]
    if networks and (len(networks) > len(roles) or 'source_network' not in spec.resources):
        raise PathInputError('路网文件数量与当前任务不匹配。')
    if len(routes) > 1 or routes and 'route_pool' not in spec.resources:
        raise PathInputError('当前任务不接受该车流文件。')
    bound = []
    rejected = {}
    for role, (record, local) in zip(roles, networks):
        if local:
            path, data, name = local
            (record,) = await register_files(
                manager, state, {'resource_type': 'network'}, [(data, name)], origin=path
            )
        bind(state, record, 'network', role)
        bound.append(record['filename'])
    if parts:
        mode = task.slots.get('area_mode')
        if task.kind == 'real_network_generation' and not mode and len(parts) == 1:
            (record,) = await register_files(manager, state, {'resource_type': 'polygon'}, parts)
            task.slots['_upload_descriptor'] = record
            logger.info('[文件接收] 已解析区域文件，等待用户指定用途，尚未绑定。')
            return None
        elif mode in FILE_MODES and mode in spec.resources:
            if len(parts) != 1:
                raise PathInputError('当前区域只需要一份文件。')
            (record,) = await register_files(manager, state, {'resource_type': mode}, parts, **planning)
            if mode not in record['available_modes']:
                raise PathInputError('文件与当前区域类型不匹配。')
            bind(state, record, mode, mode)
            bound.append(record['name'])
        else:
            allowed = allowed_roles(task.slots.get('method')).intersection(spec.resources)
            if not allowed:
                raise PathInputError('请先明确文件的用途或选择对应的区域方式。')
            control = dict(
                resource_type='demand_input',
                roles=allowed,
                role=task.interaction.get('role') or sorted(allowed)[0],
            )
            records = await register_files(manager, state, control, parts, rejected=rejected, **planning)
            if routes and any(r['role'] == 'route_pool' for r in records):
                raise PathInputError('请只提供一份候选路线池。')
            for r in records:
                bind(state, r, input_kind(r), r['role'])
                bound.append(r['name'])
    for record in routes:
        bind(state, record, 'demand', 'route_pool')
        bound.append(record['filename'])
    logger.info('[路径解析] 已校验并绑定 {} 个本地输入文件，继续检查任务参数。', len(bound))
    return rejected.get('demand_input')
