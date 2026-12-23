"""Shared validation and submission for the seven traffic generation methods."""

from backend.domain.messages import FocusedObject
from backend.domain.validation import combination, validation_issue
from backend.skill_runtime.traffic_models import TrafficRequest, METHOD_LABELS, ROLE_LABELS
from backend.infrastructure.logging import logger
from backend.domain.confirmation import confirmed_payload
from backend.domain.output_choice import normalize_directory
from backend.agent.tools.network_source import resolve_network
from backend.domain.interaction import ActionResult, ask, choice_items

LEVELS = {'light': '轻', 'medium': '中', 'heavy': '重'}
REQUIREMENTS = {
    'method': '车流生成方式', 'network_id': '源路网', 'traffic_level': '车流程度',
    'vehicle_count': '车辆总数或小时流率（二选一）',
    'origin': '起点道路 Edge ID 或唯一名称，区分方向',
    'destination': '终点道路 Edge ID 或唯一名称',
}
FORMATS = {
    'edge_od': 'Edge OD CSV: origin_edge,destination_edge,begin,end,vehicle_count 或 rate_vph，秒',
    'od_data': 'CSV: origin_lon,origin_lat,destination_lon,destination_lat + depart 或 begin,end,vehicle_count',
    'zones': '交通分区 TAZ XML、唯一分区 ID 和边界的 GeoJSON 或 Shapefile ZIP',
    'od_matrix': '分区 OD CSV: origin_zone,destination_zone,begin,end,vehicle_count 或 tazRelation XML，分区编号一致',
    'inflows': '入口流量 CSV: source_edge,begin,end,vehicle_count 或 rate_vph，单位秒、辆或辆/小时',
    'turns': '转向比例 CSV: from_edge,to_edge,begin,end,probability；同一进口同一时段概率和为 1',
    'counts': '流量 CSV: edge_id,begin,end,count 或 detector_id,begin,end,count 加位置映射，秒、非负整数',
    'detectors': '检测器位置映射 CSV: detector_id,edge_id,lane_id,pos_m（米）或 detectorDefinition XML',
    'gps': '轨迹 CSV: vehicle_id,timestamp,lon,lat，每车至少两个点，时间单位秒或带时区日期加 time_origin',
    'route_pool': '候选路线池 .rou.xml，覆盖所有正流量道路',
}


def ask_input(task, role, text=None, *, coverage=None, issue=None):
    from backend.skill_runtime.traffic_models import allowed_roles, REQUIRED_ROLES

    if not role:
        return ask(task, text, validation=issue)
    slots = task.slots
    method = slots.get('method')
    needed = list(REQUIRED_ROLES.get(method, ()))
    provided = slots.get('inputs', {})
    if method == 'detector' and (slots.get('engine') == 'dfrouter' or 'detectors' in provided):
        needed.append('detectors')
    if role not in needed:
        needed.append(role)
    automatic = method == 'taz_od' and provided.get('zones', '').startswith('admin_')
    correcting = bool(text and role in provided)
    files = [dict(label=ROLE_LABELS[r], provided=r in provided and not (correcting and r == role)) for r in needed]
    roles = sorted((allowed_roles(method) - set(provided)) | {role})
    if correcting or automatic:
        # Either member of an inconsistent pair can be replaced. Recheck before confirming.
        roles = sorted(allowed_roles(method))
    if slots.get('engine') == 'dfrouter':
        roles = [r for r in roles if r != 'route_pool']
    formats = {k: FORMATS[k] for k in roles}
    if 'counts' in roles and slots.get('engine') == 'dfrouter':
        formats['counts'] = '按分钟 CSV: Detector;Time;qPKW;qLKW;vPKW;vLKW，速度 km/h'
    elif 'counts' in roles and 'detectors' in provided and not correcting:
        formats['counts'] = '流量 CSV: detector_id,begin,end,count，秒、非负整数'
    if 'gps' in roles:
        formats['gps'] += '，' + ('本地坐标，米' if slots.get('crs') == 'local_xy' else 'WGS84 经度、纬度')
    details = dict(formats=formats, required=needed, crs=slots.get('crs','EPSG:4326'), replacing=correcting)
    if automatic:
        details['admin_zones'] = {k:(coverage or {}).get(k) for k in ('zone_count','scope_edges','mapped_edges')}
    return ask(task, formats.get(role, ROLE_LABELS[role]), role=role, resource_type='demand_input',
               roles=roles, files=files, details=details, diagnostic=text, validation=issue)


def traffic_request(slots):
    data = {k: v for k, v in slots.items() if k in TrafficRequest.model_fields and k != 'source_sha256'}
    return TrafficRequest.model_validate(data)


def quantity_options(method):
    if method == 'random':
        return ['traffic_level', 'vehicle_count', 'rate_vph']
    return ['vehicle_count', 'rate_vph']


class PrepareTraffic:

    def __init__(self, manager=None):
        self.manager = manager

    async def run(self, state):
        task = state.active_task
        s = task.slots
        method = s.get('method')
        if not method:
            return ask(task, REQUIREMENTS['method'], slot='method', items=choice_items('method', METHOD_LABELS))
        record = await resolve_network(state, self.manager)
        if not record:
            # The source network is still missing. Independent non-file facts
            # can already be collected in the same turn, before binding a network.
            try:
                missing = traffic_request(s).required_missing()
            except ValueError as exc:
                task.interaction.update(diagnostic=str(exc), validation=validation_issue(exc))
            else:
                task.interaction['questions'] = {k: REQUIREMENTS[k] for k in missing
                                                 if k in REQUIREMENTS and k != 'network_id'}
                if 'vehicle_count' in missing or 'traffic_level' in missing:
                    task.interaction['quantity_options'] = quantity_options(method)
            return ActionResult()
        if method == 'taz_od':
            inputs = s.setdefault('inputs', {})
            if inputs.get('zones', '').startswith('admin_'):
                inputs.pop('zones')
            if ('zones' not in inputs and s.get('vehicle_class', 'passenger') == 'passenger'
                    and 'taz' in record.get('artifacts', [])
                    and record.get('metadata', {}).get('admin_zones', {}).get('status') == 'ready'):
                inputs['zones'] = 'admin_' + record['id']
                logger.info('[分区匹配] 已绑定当前真实路网的行政分区，用户自行提供的分区优先。')
        if s.get('upload_role'):
            role = s['upload_role']
            return ask_input(task, role)
        if method == 'od_pair':
            # A resumed task may still carry slots from an older confirmation.
            s.pop('traffic_level', None)
            s.pop('arrival_process', None)
            if s.get('vehicle_count') is not None and s.get('rate_vph') is not None:
                return ask(task, REQUIREMENTS['vehicle_count'], diagnostic='conflicting_quantities',
                           slot='vehicle_count', validation=combination('conflicting_quantities',
                           ['vehicle_count','rate_vph'], REQUIREMENTS['vehicle_count']).issue)
        normalize_directory(s)
        try:
            request = traffic_request(s)
            missing = request.required_missing()
        except ValueError as exc:
            return ask(task, '车流参数', diagnostic=str(exc), validation=validation_issue(exc))
        if missing:
            files = [k[7:] for k in missing if k.startswith('inputs.')]
            if files:
                return ask_input(task, files[0], coverage=record.get('metadata', {}).get('admin_zones'))
            questions = {k: REQUIREMENTS.get(k, k) for k in missing}
            if 'traffic_level' in missing:
                items = choice_items('traffic_level', LEVELS)
                return ask(task, '车流需求', items=items, questions=questions,
                           quantity_options=quantity_options(method))
            alternatives = {}
            if 'vehicle_count' in missing:
                alternatives['quantity_options'] = quantity_options(method)
            if {'origin', 'destination', 'vehicle_count'} <= questions.keys() and not s.get('via_edge_ids'):
                alternatives.update(role='edge_od', resource_type='demand_input',
                                    roles=['edge_od'], alternative_file=FORMATS['edge_od'])
            return ask(task, '车流生成参数', questions=questions, **alternatives)
        try:
            catalog = await self.manager.source_catalog(state.user_id, record['id'])
            files = await self.manager.traffic_input_files(
                state.user_id, request.inputs, state.current_session_id
            )
            from backend.infrastructure.sumo.traffic_preflight import preflight

            batch = await preflight(request, files, catalog)
            if request.edge_csv:
                request = request.model_copy(update={k: batch[k] for k in ('begin','end')})
        except ValueError as exc:
            logger.warning('[参数校验] 车流方式 {} 的输入未通过校验，原因 {}', method, str(exc))
            # Permit replacing whichever input the last user supplied without losing other roles.
            fallback = 'od_matrix' if request.admin_zones else next(reversed(request.inputs), None)
            role = getattr(exc, 'role', fallback)
            return ask_input(task, role, '车流参数或文件需要修正：' + str(exc), issue=validation_issue(exc))
        task.payload = {
            **request.model_dump(mode='json', exclude_none=True),
            'source_sha256': catalog.source_sha256,
        }
        task.review = {k: batch[k] for k in ('input_records','vehicle_count') if batch and k in batch}
        if request.edge_csv:
            logger.info('[Edge OD 校验] 已核对 {} 组起终点、分时需求及源路网编号，等待用户确认。', batch['input_records'])
        logger.info('[资源解析] 已核对{}的源路网，匹配 {} 类输入，仿真时段 {} 至 {} 秒。',
                    METHOD_LABELS[method], len(request.inputs), request.begin, request.end)
        return ActionResult()


class SubmitTraffic:

    def __init__(self, manager=None):
        self.manager = manager

    async def run(self, state):
        task = state.active_task
        result = await self.manager.submit_traffic(
            state.user_id,
            confirmed_payload(state),
            task.action_request_id,
            session_id=state.current_session_id,
        )
        return ActionResult(object=FocusedObject(
            type='job', id=result['id'], title='车流生成任务',
            attributes={'network_id': result['network_id'], 'status': result['status']}))
