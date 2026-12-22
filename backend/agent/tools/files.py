"""Read-only task-local evidence. No tool accepts a path or a model-supplied identifier."""
import asyncio
from backend.domain.interaction import ActionResult
from backend.skill_runtime.operation_labels import field_name
from backend.domain.resources import active_files
from backend.skill_runtime.traffic_models import TrafficRequest, REQUIRED_ROLES
from backend.infrastructure.sumo.traffic_preflight import preflight, check_files
from backend.infrastructure.logging import logger

FILE_TOOLS = {'inspect_files', 'compare_file_versions', 'check_file_compatibility'}


LABELS = {
    'format': '格式', 'kind': '类型', 'feature_count': '要素数', 'records': '记录数',
    'columns': '字段', 'candidate_roles': '候选用途', 'available_modes': '路网范围用途',
    'mapping': '字段映射', 'incomplete_rows': '不完整行', 'bbox': '外包矩形', 'crs': '坐标系',
    'time_range': '原始时间范围', 'nodes': '节点数', 'edges': '道路数', 'vehicles': '车辆数',
    'area_mode': '区域方式', 'root': '根元素', 'elements': '元素计数',
}
AREA = {'od_extent': 'OD 范围', 'polygon': '多边形范围', 'taz_extent': '交通分区范围'}


def describe(profile):
    parts = []
    for key, value in profile.items():
        if key in ('candidate_roles', 'available_modes'):
            value = [f"{AREA.get(item) or field_name(item)}（{item}）" for item in value]
        if isinstance(value, dict):
            value = '、'.join(f'{a} → {b}' for a, b in value.items())
        elif isinstance(value, list):
            value = '、'.join(map(str, value))
        if value != '':
            parts.append(f'{LABELS.get(key, key)} {value}')
    return '，'.join(parts)


def file_tools(state):
    task = state.active_task
    if not task:
        return set()
    if not task.file_history and not task.slots.get('_upload_descriptor'):
        return set()
    files = dict(active_files(task))
    if any(ref['session_id'] != state.current_session_id for ref in files.values()):
        return set()
    tools = {'inspect_files'} if files or task.slots.get('_upload_descriptor') else set()
    if any(len(task.file_history[key]) > 1 for key in files):
        tools.add('compare_file_versions')
    method = task.slots.get('method')
    inputs = task.slots.get('inputs', {})
    if (task.kind == 'traffic_generation' and method in REQUIRED_ROLES and inputs
            and set(REQUIRED_ROLES[method]) <= inputs.keys()
            and all(files.get(k, {}).get('resource_id') == v for k, v in inputs.items())
            and (method in ('taz_od', 'detector', 'geo_od', 'gps') or
                 ('source_network' in files and files['source_network']['resource_id'] == task.slots.get('network_id')))):
        tools.add('check_file_compatibility')
    return tools


async def inspect(manager, state, tool):
    task = state.active_task
    if tool not in file_tools(state):
        raise ValueError('文件未绑定或已失效')
    if tool == 'check_file_compatibility':
        values = {k: v for k, v in task.slots.items() if k in TrafficRequest.model_fields}
        request = TrafficRequest.model_validate(values)
        paths = await manager.traffic_input_files(state.user_id, request.inputs, state.current_session_id)
        catalog = None
        if 'source_network' in task.resources and task.resources['source_network']['resource_id'] == request.network_id:
            catalog = await manager.source_catalog(state.user_id, request.network_id)
        try:
            if catalog is None:
                await asyncio.to_thread(check_files, request, paths, None)
                return ActionResult(text='文件字段与关联编号预检通过，仍需绑定路网并验证投影和道路。')
            await preflight(request, paths, catalog)
        except ValueError as exc:
            logger.warning('[文件预检] 未通过 method={} reason={}', request.method, str(exc)[:180])
            return ActionResult(text='文件预检未通过。' + str(exc)[:300])
        return ActionResult(text='当前输入通过该方式的文件预检，路线可用性仍需实际生成验证。')
    lines = []
    if tool == 'inspect_files' and not task.slots.get('upload_id'):
        pending = task.slots.get('_upload_descriptor')
        if pending:
            lines.append(f"待确定用途的文件 {pending['name']}，支持 {'、'.join(pending['available_modes'])}")
    for role, item in active_files(task):
        history = task.file_history[role]
        if tool == 'compare_file_versions':
            if len(history) < 2:
                continue
            old = history[-2]
            changed = [k for k in old['profile'].keys() | item['profile'].keys()
                       if old['profile'].get(k) != item['profile'].get(k)]
            content = '仅能比较摘要'
            if old['sha256'] and item['sha256']:
                content = '文件内容相同' if old['sha256'] == item['sha256'] else '文件内容已变化'
            differences = '、'.join(LABELS.get(k, k) for k in sorted(changed)) or '无'
            lines.append(f"{field_name(role)}（{role}）从 v{old['version']} {old['filename']} 换为 v{item['version']} "
                         f"{item['filename']}，{content}，摘要差异项 {differences}")
        else:
            profile = item['profile']
            detail = describe(profile)
            lines.append(f"{field_name(role)}（{role}）v{item['version']} {item['filename']} {detail[:350]}")
    return ActionResult(text='\n'.join(lines))


