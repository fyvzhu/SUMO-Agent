"""One demand Flow selects seven Skills while preserving E_Agent task lifecycle."""

from backend.task.action.base import Action, ActionResult
from backend.domain.messages import BotMessage, FocusedObject
from backend.skill_runtime.traffic_models import TrafficRequest, METHOD_LABELS, ROLE_LABELS
from backend.infrastructure.logging import logger
from backend.task.flow.confirmation import confirmed_payload
from backend.task.flow.output import normalize_directory
from backend.task.flow.collection import resolve_network
from backend.task.flow.interaction import ask, choice_items

LEVELS = {'light': '轻', 'medium': '中', 'heavy': '重'}
PROMPTS = {
    'method': '请选择车流生成方式：',
    'network_id': '请发送右侧需要使用的路网，或提供完整路网文件名。',
    'traffic_level': '请选择车流程度：',
    'vehicle_count': '请提供车辆总数或小时流率（二选一），例如“300辆”或“每小时600辆”。',
    'origin': '请提供起点道路的完整 Edge ID；中文道路名存在多个方向时需明确具体路段。',
    'destination': '请提供终点道路的完整 Edge ID。',
}
FILE_PROMPTS = {
    'od_data': '请上传经纬度 OD CSV：origin_lon、origin_lat、destination_lon、destination_lat，以及逐车 depart，或聚合 begin、end、vehicle_count。默认 WGS84。',
    'zones': '请上传交通分区 TAZ XML、带唯一分区ID的 GeoJSON，或完整 Shapefile ZIP。需保留各区几何，不能只提供总范围。',
    'od_matrix': '请上传分区 OD CSV：origin_zone、destination_zone、begin、end、vehicle_count；也可上传 SUMO tazRelation XML。编号需与分区一致。',
    'inflows': '请上传入口流量 CSV：source_edge、begin、end，以及 vehicle_count 或 rate_vph。转向比例还需要入口流量。',
    'turns': '请上传转向比例 CSV：from_edge、to_edge、begin、end、probability（0–1）；也可上传 SUMO turns XML。每入口每时段比例之和需为1。',
    'counts': '请上传计数 CSV：edge_id、begin、end、count；若按检测器编号记录，提供 detector_id、begin、end、count，并另上传检测器映射。dfrouter 使用原生分钟测量格式。',
    'detectors': '请上传检测器映射 CSV：detector_id、edge_id、lane_id、pos_m；也可上传 detectorDefinition XML。',
    'gps': '请上传轨迹 CSV：vehicle_id、timestamp、lon、lat；timestamp 为仿真秒，实际日期请同时指定含时区的 time_origin。默认 WGS84。',
    'route_pool': '请上传包含候选路线的 SUMO ROU 文件，或发送右侧已有车流作为候选路线池。',
}


def ask_input(task, role, text=None):
    from backend.skill_runtime.traffic_models import allowed_roles, REQUIRED_ROLES

    if not role:
        return ask(task, text)
    slots = task.slots
    method = slots.get('method')
    needed = list(REQUIRED_ROLES.get(method, ()))
    if method == 'detector' and slots.get('engine') == 'dfrouter':
        needed.append('detectors')
    if role not in needed:
        needed.append(role)
    provided = slots.get('inputs', {})
    files = [dict(label=ROLE_LABELS[r], provided=r in provided) for r in needed]
    roles = sorted((allowed_roles(method) - set(provided)) | {role})
    return ask(
        task, text or FILE_PROMPTS[role], role=role, resource_type='demand_input', roles=roles, files=files
    )


def generation_summary(request: TrafficRequest, filename: str) -> str:
    lines = ['请确认车流生成参数：', f'路网：{filename}', f'方式：{METHOD_LABELS[request.method]}',
             f'时段：{request.begin:g}–{request.end:g} 秒']
    if request.method == 'random':
        if request.vehicle_class != 'passenger':
            types = {'truck': '货车', 'bus': '公交车', 'bicycle': '自行车'}
            lines.append('车型：' + types[request.vehicle_class])
        if request.vehicle_count is not None:
            lines.append(f'预计车辆数：{request.vehicle_count} 辆')
        elif request.rate_vph is not None:
            lines.append(f'小时流率：{request.rate_vph:g} 辆/小时')
        else:
            lines.append('程度：' + LEVELS[request.traffic_level])
        lines.append('发车方式：泊松发车，实际数量会围绕预期数量波动。')
    elif request.method == 'od_pair':
        lines.extend([f'起点：{request.origin}', f'终点：{request.destination}'])
        if request.via_edge_ids:
            lines.append('途经道路：' + ' → '.join(request.via_edge_ids))
        if request.vehicle_class != 'passenger':
            lines.append(f'车型：{request.vehicle_class}')
        if request.vehicle_count is not None:
            lines.append(f'车辆总数：{request.vehicle_count} 辆')
        else:
            lines.append(f'小时流率：{request.rate_vph:g} 辆/小时')
    else:
        vehicle = ('按原生PKW/LKW数据分别生成乘用车和货车'
                   if request.method == 'detector' and request.engine == 'dfrouter' else request.vehicle_class)
        lines[-1] += f'；车型：{vehicle}'
        if request.vehicle_count is not None:
            lines.append(f'总车辆数 {request.vehicle_count}')
        elif request.rate_vph is not None:
            lines.append(f'小时流率 {request.rate_vph}')
        elif request.traffic_level:
            lines.append('程度 ' + LEVELS[request.traffic_level])
        else:
            lines.append('按输入数据的记录和计数')
    if request.inputs:
        lines.append('输入：' + '、'.join(ROLE_LABELS[k] for k in request.inputs))
    return '\n'.join(lines)


class PrepareTraffic(Action):
    name = 'action_prepare_traffic'

    def __init__(self, manager=None):
        self.manager = manager

    async def run(self, state, action_kwargs):
        task = state.active_task
        s = task.slots
        method = s.get('method')
        if not method:
            return ask(task, PROMPTS['method'], items=choice_items('method', METHOD_LABELS))
        record = await resolve_network(state, self.manager)
        if not record:
            return ActionResult()
        if s.get('upload_role'):
            role = s['upload_role']
            return ask_input(task, role)
        if method == 'od_pair':
            # A resumed task may still carry slots from an older confirmation.
            s.pop('traffic_level', None)
            s.pop('arrival_process', None)
            if s.get('vehicle_count') is not None and s.get('rate_vph') is not None:
                return ask(task, '总数与流率不能同时指定。' + PROMPTS['vehicle_count'], slot='vehicle_count')
        normalize_directory(s)
        data = {k: v for k, v in s.items() if k in TrafficRequest.model_fields and k != 'source_sha256'}
        try:
            request = TrafficRequest.model_validate(data)
        except ValueError as exc:
            return ask(task, '车流参数需要修正：' + str(exc))
        missing = request.required_missing()
        if missing:
            key = missing[0]
            if key.startswith('inputs.'):
                role = key[7:]
                return ask_input(task, role)
            if key == 'traffic_level':
                items = choice_items(key, LEVELS)
                for item, aliases in zip(items, (['轻度'], ['中等', '中度'], ['重度'])):
                    item['aliases'] = aliases
                return ask(task, PROMPTS[key], items=items, slot=key)
            return ask(task, PROMPTS.get(key, '请补充参数：' + key), slot=key)
        try:
            catalog = await self.manager.source_catalog(state.user_id, record['id'])
            files = await self.manager.traffic_input_files(
                state.user_id, request.inputs, state.current_session_id
            )
            from backend.infrastructure.sumo.traffic_preflight import preflight

            await preflight(request, files, catalog)
        except ValueError as exc:
            logger.warning('[参数校验] 车流方式 {} 的输入未通过校验，原因 {}', method, str(exc))
            # Permit replacing whichever input the last user supplied without losing other roles.
            role = getattr(exc, 'role', next(reversed(request.inputs), None))
            return ask_input(task, role, '车流参数或文件需要修正：' + str(exc))
        task.payload = {
            **request.model_dump(mode='json', exclude_none=True),
            'source_sha256': catalog.source_sha256,
        }
        task.summary = generation_summary(request, record.get('filename') or record['id'])
        logger.info('[资源解析] 已核对{}的源路网，匹配 {} 类输入，仿真时段 {} 至 {} 秒。',
                    METHOD_LABELS[method], len(request.inputs), request.begin, request.end)
        return ActionResult()


class SubmitTraffic(Action):
    name = 'action_submit_traffic'

    def __init__(self, manager=None):
        self.manager = manager

    async def run(self, state, action_kwargs):
        task = state.active_task
        result = await self.manager.submit_traffic(
            state.user_id,
            confirmed_payload(state),
            task.action_request_id,
            session_id=state.current_session_id,
        )
        return ActionResult(
            messages=[
                BotMessage(
                    text='已提交车流生成任务，正在处理，请稍等。',
                    object=FocusedObject(
                        type='job',
                        id=result['id'],
                        title='车流生成任务',
                        attributes={'network_id': result['network_id'], 'status': result['status']},
                    ),
                )
            ]
        )
