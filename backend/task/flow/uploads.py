"""Message-local upload controls and server-verified network file binding."""

from __future__ import annotations

FILE_MODES = frozenset({"polygon", "od_extent", "taz_extent"})


def upload_for_history(control):
    if not isinstance(control, dict) or not control.get('role') or not control.get('task_id'):
        return None
    return {**control, 'label': '上传相关文件'}


def upload_control(state):
    task = state.active_task
    req = task.interaction if task else {}
    if req.get('kind') != 'resource':
        return None
    role = req['role']
    control = dict(task_id=req['id'], label='上传相关文件', role=role)
    if req.get('step_id') != task.step_id:
        return None
    if role in FILE_MODES:
        control.update(
            resource_type=role,
            accept={'polygon': '.geojson,.json', 'od_extent': '.csv', 'taz_extent': '.geojson,.json,.zip'}[
                role
            ],
        )
    elif req.get('resource_type') == 'network':
        control.update(accept='.net.xml', resource_type='network')
    elif req.get('resource_type') == 'demand_pair':
        control.update(
            accept='.net.xml,.rou.xml',
            resource_type='demand_pair',
            roles=['source_network', 'source_demand'],
            multiple=True,
        )
    elif req.get('resource_type') == 'demand_input':
        roles = req['roles']
        control.update(
            accept='.csv' if role == 'edge_od' else '.csv,.xml,.geojson,.json,.zip',
            resource_type='demand_input',
            roles=roles,
            multiple=len(roles) > 1,
        )
    else:
        return None
    return control


def file_guidance(control):
    from backend.config.config import settings

    role = control['role']
    suffix = {
        'polygon': 'area.geojson',
        'taz_extent': 'zones.zip',
        'zones': 'zones.xml',
        'route_pool': 'routes.rou.xml',
        'source_network': 'example.net.xml',
        'source_demand': 'example.rou.xml',
    }.get(role, 'example.net.xml' if control['resource_type'] == 'network' else 'data.csv')
    sample = settings.input_directories[0] / suffix
    sidebar = '' if role in FILE_MODES else '，或从右侧仿真资源栏发送已有文件'
    count = '一个或多个' if control.get('multiple') else ''
    return f'可直接发送{count}文件路径（例如 {sample}），也可点击下方“上传相关文件”{sidebar}。'
