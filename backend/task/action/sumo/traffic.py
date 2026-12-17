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
    'edge_od': '多组请上传 Edge OD CSV，每行一组，时间单位为秒。可用 rate_vph（辆/小时）替代 vehicle_count。表头示例：\norigin_edge,destination_edge,begin,end,vehicle_count',
    'od_data': '请上传经纬度 OD CSV：origin_lon、origin_lat、destination_lon、destination_lat，以及逐车 depart，或聚合 begin、end、vehicle_count。默认 WGS84。',
    'zones': '请上传交通分区 TAZ XML、带唯一分区ID的 GeoJSON，或完整 Shapefile ZIP。需保留各区几何，不能只提供总范围。',
    'od_matrix': '请上传分区 OD CSV：origin_zone、destination_zone、begin、end、vehicle_count；也可上传 SUMO tazRelation XML。编号需与分区一致。',
    'inflows': """入口流量文件（CSV）
用于描述每条入口道路在指定时段内进入路网的车辆数量。
- source_edge：入口道路 Edge ID
- begin：开始时间（秒）
- end：结束时间（秒）
- vehicle_count：车辆总数，或使用 rate_vph 指定小时流量（辆/小时）""",
    'turns': """转向比例文件（CSV）
用于描述车辆从进口道路驶向不同出口道路的概率。
- from_edge：进口道路 Edge ID
- to_edge：出口道路 Edge ID
- begin：开始时间（秒）
- end：结束时间（秒）
- probability：转向概率（0～1）
请确保同一进口道路在同一时段内的转向概率之和为 1。""",
    'counts': """为了根据道路检测器流量生成车流，请按数据来源选择以下一种方式。

1. 按道路统计，只需上传一份流量 CSV
每行记录一个时段内通过一条有向道路的车辆数。
表头：edge_id,begin,end,count
示例：A0A1,0,1800,68（前 30 分钟有 68 辆车通过）
- edge_id：当前路网中的道路 Edge ID，请替换示例编号
- begin、end：统计开始和结束时间（秒），各时段不能重叠
- count：该方向全部可用车道的通过车辆数（非负整数）

2. 按检测器统计，请上传流量 CSV 和位置映射文件
流量表头：detector_id,begin,end,count
示例：D01,0,1800,35
用检测器编号代替道路编号，count 填该检测器在时段内的计数。每条道路应覆盖该方向全部可用车道，同一时段每条车道只计一次。""",
    'detectors': """检测器位置映射文件（CSV）
表头：detector_id,edge_id,lane_id,pos_m
示例：D01,A0A1,A0A1_0,20
- detector_id：与流量文件一致的检测器编号
- edge_id：检测器所在道路的 Edge ID
- lane_id：该道路上的车道 ID
- pos_m：从车道起点沿行驶方向量到检测器的距离（米）
已有 SUMO detectorDefinition XML 也可直接上传。""",
    'gps': """请上传车辆轨迹文件（CSV），每行记录一辆车在某个时刻的位置。
表头：vehicle_id,timestamp,lon,lat
- vehicle_id：车辆编号，同一辆车的所有记录使用相同编号
- timestamp：从仿真零点起算的时间（秒），例如第 60 秒填 60
{coordinates}
每辆车请提供至少两个轨迹点，时间不能重复或超出生成时段，位置应在路网道路附近。
如使用实际日期时间，请在对话中指定仿真零点 time_origin，例如 2026-12-17T08:00:00+08:00，轨迹时间也需带时区。""",
    'route_pool': '请上传包含候选路线的 SUMO ROU 文件，或发送右侧已有车流作为候选路线池。',
}


def detector_prompt(engine, role, provided):
    if role == 'detectors':
        return ('请重新提供' if role in provided else '请补充') + FILE_PROMPTS['detectors']
    if engine == 'dfrouter':
        text = """请上传按分钟统计的检测器流量文件（CSV），每行对应一个检测器的一分钟。
表头：Detector;Time;qPKW;qLKW;vPKW;vLKW
- Detector：检测器编号
- Time：从仿真零点起的分钟数
- qPKW、qLKW：这一分钟内通过的乘用车数、货车数
- vPKW、vLKW：对应的平均车速（千米/小时）"""
    elif 'detectors' in provided:
        text = ('已收到检测器位置映射，请提供流量 CSV，每行填写检测器编号、开始时间和结束时间（秒）、'
                '该时段的通过车辆数（非负整数）。\n表头：detector_id,begin,end,count')
    else:
        text = FILE_PROMPTS['counts']
    if 'detectors' not in provided:
        text += '\n' + FILE_PROMPTS['detectors']
    if engine != 'dfrouter' and 'route_pool' not in provided:
        text += '\n\n可选文件：候选路线（.rou.xml）。不提供时系统自动生成，提供时请覆盖所有正流量道路。'
    return text


def ask_input(task, role, text=None, *, coverage=None):
    from backend.skill_runtime.traffic_models import allowed_roles, REQUIRED_ROLES

    if not role:
        return ask(task, text)
    slots = task.slots
    method = slots.get('method')
    needed = list(REQUIRED_ROLES.get(method, ()))
    provided = slots.get('inputs', {})
    if method == 'detector' and (slots.get('engine') == 'dfrouter' or 'detectors' in provided):
        needed.append('detectors')
    if role not in needed:
        needed.append(role)
    automatic = method == 'taz_od' and provided.get('zones', '').startswith('admin_')
    if automatic and role == 'od_matrix' and not text:
        detail = ''
        if coverage and coverage.get('scope_edges'):
            detail = (f"共 {coverage['zone_count']} 个分区，覆盖范围内 {coverage['scope_edges']} 条可通行道路中的 "
                      f"{coverage['mapped_edges']} 条。")
        text = ('已选用该路网的 OSM 行政分区（乘用车）。' + detail + '编号见路网资源文件“分区编号与名称”。\n'
                + FILE_PROMPTS[role] + '\n如需自定义分区，可同时上传分区文件。')
    if method == 'turn_ratio' and not text:
        if not provided:
            text = ('为了根据交叉口转向比例生成车流，请提供以下两个文件：\n\n'
                    f"1. {FILE_PROMPTS['inflows']}\n\n2. {FILE_PROMPTS['turns']}")
        else:
            text = ('请重新提供' if role in provided else '请补充') + FILE_PROMPTS[role]
    correcting = bool(text and role in provided)
    files = [dict(label=ROLE_LABELS[r], provided=r in provided and not (correcting and r == role)) for r in needed]
    roles = sorted((allowed_roles(method) - set(provided)) | {role})
    if method == 'detector' and role in ('counts', 'detectors'):
        guide = detector_prompt(slots.get('engine'), role, provided)
        text = f'{text}\n{guide}' if text else guide
    if role == 'gps' and not text:
        if slots.get('crs') == 'local_xy':
            coordinates = '- lon、lat：路网本地坐标 x、y（米）\n示例（同一辆车的两行数据）\ncar01,0,100,200\ncar01,5,120,200'
        else:
            coordinates = ('- lon、lat：WGS84 经度、纬度（十进制度），先经度后纬度\n'
                           '示例（同一辆车的两行数据）\ncar01,0,113.110004,23.028934\ncar01,4,113.109726,23.028809')
        text = FILE_PROMPTS[role].format(coordinates=coordinates)
    if correcting and role in {'inflows', 'turns', 'zones', 'od_matrix'}:
        text += '\n' + FILE_PROMPTS[role]
    if correcting or automatic:
        # Either member of an inconsistent pair can be replaced. Recheck before confirming.
        roles = sorted(allowed_roles(method))
    if slots.get('engine') == 'dfrouter':
        roles = [r for r in roles if r != 'route_pool']
    return ask(
        task, text or FILE_PROMPTS[role], role=role, resource_type='demand_input', roles=roles, files=files
    )


VEHICLE_NAMES = {'truck': '货车', 'bus': '公交车', 'bicycle': '自行车'}

# Keep file order independent of the order in which users supply resources.
INPUT_NAMES = {
    'edge_od': 'Edge OD',
    'od_data': '经纬度 OD 数据',
    'zones': '交通分区',
    'od_matrix': '分区 OD 矩阵',
    'inflows': '入口流量',
    'turns': '转向比例',
    'counts': '检测器流量',
    'detectors': '检测器位置映射',
    'route_pool': '候选路线',
    'gps': 'GPS 车辆轨迹',
}


def _generation_details(request: TrafficRequest, batch) -> dict[str, str]:
    """Only method-specific values belong here. Shared fields render once below."""
    details = {}
    if request.edge_csv:
        details['Edge OD'] = f"{batch['input_records']} 组，按 CSV 各行时段生成。"
        if 'expected_exact_count' in batch:
            details['车辆总数'] = f"{batch['expected_exact_count']} 辆"
        else:
            details['车辆总数或小时流率'] = '按 CSV 各行设置'
    elif request.method in ('random', 'od_pair'):
        random = request.method == 'random'
        if not random:
            details['起点'] = request.origin
            details['终点'] = request.destination
            if request.via_edge_ids:
                details['途经道路'] = ' → '.join(request.via_edge_ids)
        if request.vehicle_count is not None:
            details['预计车辆数' if random else '车辆总数'] = f'{request.vehicle_count} 辆'
        elif request.rate_vph is not None:
            details['小时流率'] = f'{request.rate_vph:g} 辆/小时'
        elif random:
            details['程度'] = LEVELS[request.traffic_level]
        if random:
            details['发车方式'] = '泊松发车，实际数量会围绕预期数量波动。'
    elif request.method == 'taz_od':
        if request.admin_zones:
            details['分区来源'] = '该路网自动生成的 OSM 行政分区（乘用车）'
        if request.scale != 1:
            details['需求缩放系数'] = f'{request.scale:g}'
    return details


def generation_summary(request: TrafficRequest, filename: str, batch=None, *, edge_csv_name=None) -> str:
    """Render the same ordered confirmation for every traffic generation method."""
    fields = {
        '路网': filename,
        '方式': METHOD_LABELS[request.method],
        '时段': f'{request.begin:g}–{request.end:g} 秒',
    }
    if request.method == 'detector' and request.engine == 'dfrouter':
        fields['车型'] = '按检测器数据分别生成乘用车和货车'
    elif request.vehicle_class != 'passenger':
        fields['车型'] = VEHICLE_NAMES[request.vehicle_class]
    fields.update(_generation_details(request, batch))

    if request.edge_csv and edge_csv_name:
        fields['输入文件'] = edge_csv_name
    else:
        inputs = [name for role, name in INPUT_NAMES.items()
                  if role in request.inputs and not (role == 'zones' and request.admin_zones)]
        if inputs:
            fields['输入'] = '、'.join(inputs) + '文件'
    return '请确认车流生成参数：\n' + '\n'.join(f'{label}：{value}' for label, value in fields.items())


class PrepareTraffic(Action):
    name = 'action_prepare_traffic'

    def __init__(self, manager=None):
        self.manager = manager

    async def run(self, state, action_kwargs):
        task = state.active_task
        s = task.slots
        method = s.get('method')
        # A sidebar selection immediately before this request is explicit, even
        # when the user still needs to choose a generation method.
        if not s.get('network_id') and not s.get('network_reference') and s.get('upload_role') != 'source_network':
            session = state.current_session()
            last = session.turns[-1].user_message.object if session and session.turns else None
            focus = state.focused_object
            if last and last.type == 'network' and focus and focus.type == 'network' and last.id == focus.id:
                s['network_id'] = focus.id
        if not method:
            return ask(task, PROMPTS['method'], items=choice_items('method', METHOD_LABELS))
        record = await resolve_network(state, self.manager)
        if not record:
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
                return ask_input(task, role, coverage=record.get('metadata', {}).get('admin_zones'))
            if key == 'origin' and not s.get('destination') and not s.get('via_edge_ids') and not any(
                s.get(k) is not None for k in ('vehicle_count', 'rate_vph')
            ):
                return ask(task, '单组请提供起点道路的 Edge ID（有方向的道路编号）。\n' + FILE_PROMPTS['edge_od'],
                           slot='origin', role='edge_od', resource_type='demand_input', roles=['edge_od'])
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

            batch = await preflight(request, files, catalog)
            if request.edge_csv:
                request = request.model_copy(update={k: batch[k] for k in ('begin','end')})
        except ValueError as exc:
            logger.warning('[参数校验] 车流方式 {} 的输入未通过校验，原因 {}', method, str(exc))
            # Permit replacing whichever input the last user supplied without losing other roles.
            fallback = 'od_matrix' if request.admin_zones else next(reversed(request.inputs), None)
            role = getattr(exc, 'role', fallback)
            return ask_input(task, role, '车流参数或文件需要修正：' + str(exc))
        task.payload = {
            **request.model_dump(mode='json', exclude_none=True),
            'source_sha256': catalog.source_sha256,
        }
        task.summary = generation_summary(
            request, record.get('filename') or record['id'], batch,
            edge_csv_name=task.resources.get('edge_od', {}).get('filename'),
        )
        if request.edge_csv:
            logger.info('[Edge OD 校验] 已核对 {} 组起终点、分时需求及源路网编号，等待用户确认。', batch['input_records'])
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
