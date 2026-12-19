"""Staged query/edit actions using the existing collect and confirmation engine."""
import json
from backend.domain.messages import BotMessage, FocusedObject
from backend.infrastructure.logging import logger
from backend.skill_runtime.edit_models import EditParameters
from backend.skill_runtime.query_models import QueryRequest
from backend.task.action.base import Action, ActionResult
from backend.task.flow.confirmation import confirmed_payload
from backend.task.flow.output import normalize_directory
from backend.task.flow.collection import resolve_network
from backend.task.flow.interaction import ask as request_input


from backend.skill_runtime.operation_labels import EDIT_LABELS as LABELS, QUERY_LABELS


def describe_edit(model, rows):
    """Summarise the validated plan without leaking JSON or filesystem metadata."""
    op = model.operation
    details = []
    if model.edge_ids:
        details.append('道路：' + '、'.join(model.edge_ids))
    if model.lane_ids:
        details.append('车道：' + '、'.join(model.lane_ids))
    if op in {'set_speed', 'set_lane_count'}:
        key, label, unit = ('speed_kmh','限速',' km/h') if op=='set_speed' else ('num_lanes','车道数','')
        before = [f"{row['edge_id']} 为 {row[key]:.6g}{unit}" for row in rows if isinstance(row.get(key),(float,int))]
        if before:
            details.append('原'+label+'：'+'、'.join(before))
        details.append(f'新{label}：{getattr(model,key):g}{unit}')
        if op=='set_lane_count':
            if model.new_lane_turn:
                details.append('新增车道用途：'+{'left':'左转','right':'右转','straight':'直行'}[model.new_lane_turn])
            elif any(row['num_lanes']<model.num_lanes for row in rows):
                details.append('SUMO 将按原有通行方向自动分配车道功能。')
    elif op=='set_permissions':
        for label, classes in [('允许通行',model.allow),('禁止通行',model.disallow)]:
            if classes:
                details.append(label+'：'+'、'.join(classes))
    elif op=='set_oneway':
        details.append('保留方向：'+'、'.join(model.keep_edge_ids))
    elif op=='crop':
        if model.crop_edge_ids:
            details.append('保留道路：'+'、'.join(model.crop_edge_ids))
        if model.bbox:
            details.append('保留范围（本地 XY 坐标）：'+str(model.bbox))
    elif op=='set_connections':
        for item in model.connections:
            change = '增加' if item.action=='add' else '删除'
            details.append(f'{change}连接：{item.from_edge} 的车道 {item.from_lane} → {item.to_edge} 的车道 {item.to_lane}')
    elif op=='add_edge':
        item=model.new_edge
        direction='双向' if item.bidirectional else '单向'
        details.append(f'新增道路：{item.name}（{item.id}），{item.from_junction} → {item.to_junction}，{direction}，'
                       f'{item.num_lanes} 车道，限速 {item.speed_kmh:g} km/h')
        details.append('道路形状：'+(str(item.shape) if item.shape else '直线'))
    return '\n'.join(['修改内容：'+LABELS[op], *details])


def render_result(result):
    if 'edge_count' in result:
        return (f"路网概况：道路 {result['edge_count']} 条，车道 {result['lane_count']} 条，"
                f"路口 {result['junction_count']} 个；有名称道路 {result['named_edge_count']} 条。")
    if 'matches' in result:
        lines = [f"查询到 {result.get('total',len(result['matches']))} 条结果："]
        for row in result['matches']:
            identity = row.get('edge_id') or row.get('lane_id') or row.get('junction_id')
            if identity:
                detail = [f"{key}={row[key]}" for key in ('name','num_lanes','speed_kmh','length_m','from','to','allow','disallow') if row.get(key) is not None]
                lines.append(f"{identity}：" + '；'.join(detail))
            else:
                lines.append(json.dumps(row, ensure_ascii=False))
        if result.get('ambiguous'):
            lines.append('存在名称或范围歧义，修改前需要进一步选择具体路段。')
        return '\n'.join(lines)
    # Explicitly requested diagnostics/diffs contain no local file paths.
    return json.dumps(result, ensure_ascii=False, indent=2)


class PrepareNetworkOperation(Action):
    name = 'action_prepare_network_operation'
    def __init__(self, manager=None):
        self.manager = manager

    async def run(self, state, action_kwargs):
        if self.manager is None:
            raise ValueError('Network service is not configured')
        task, slots = state.active_task, state.active_task.slots
        def ask(text):
            return request_input(task, text)

        def choices(items, kind, text):
            return request_input(task, text, items=items)

        record = await resolve_network(state, self.manager)
        if not record:
            return ActionResult()
        network_id = record['id']
        try:
            catalog = await self.manager.source_catalog(state.user_id, network_id)
        except ValueError as exc:
            logger.warning('[资源解析] 路网 {} 暂时不可用，原因 {}',network_id,str(exc))
            slots.pop('network_id', None)
            return ask('该路网文件暂时无法读取，请检查后台日志或重新选择右侧路网。')
        if slots.get('reference_location'):
            if not (slots.get('center_lon') is not None and slots.get('center_lat') is not None):
                try:
                    import httpx
                    from backend.config.config import settings
                    from backend.infrastructure.sumo.real_network import resolve_place_center
                    async with httpx.AsyncClient(timeout=settings.http_timeout_seconds,
                            headers={'User-Agent':settings.osm_user_agent}) as client:
                        lon,lat,_=await resolve_place_center(client,slots['reference_location'])
                    slots.update(center_lon=lon,center_lat=lat)
                except (ValueError,RuntimeError,httpx.HTTPError):
                    logger.warning('[目标解析] 未能确定地理位置，已停止选择，等待用户补充范围')
                    return ask('参考地点无法唯一解析，请补充完整地点或提供 center_lon、center_lat 和 radius_m。')
            if not slots.get('radius_m'):
                return ask('请提供参考地点周围的范围 radius_m，单位米。')
        if task.flow_id == 'network_query':
            operation = slots.get('query_action')
            if not operation:
                operation=('compare' if slots.get('other_network_id') else 'lane_details' if slots.get('lane_ids')
                    else 'road_details' if slots.get('edge_ids') else 'search_roads' if slots.get('road_name')
                    else 'search_junctions' if slots.get('junction_id') or slots.get('road_names') else None)
            if operation not in QUERY_LABELS:
                return choices([{'label':label,'updates':{'query_action':key}} for key,label in QUERY_LABELS.items()],
                    'query_operation','请选择需要查询的内容：')
            data = {k:v for k,v in slots.items() if k in QueryRequest.model_fields and k != 'operation'}
            data['operation'] = operation
            if operation == 'compare':
                other = await resolve_network(state, self.manager, 'comparison_network')
                if not other:
                    return ActionResult()
                data['other_network_id'] = other['id']
            if operation in {'road_details','lane_details'} and not (slots.get('road_name') or slots.get('edge_ids') or slots.get('lane_ids')):
                return ask('请提供道路名称、Edge ID 或车道 Lane ID。')
            request = QueryRequest.model_validate(data)
            from backend.infrastructure.sumo.query_execution import normalize_query_targets, QueryTargetError
            try:
                request=normalize_query_targets(request,catalog)
            except QueryTargetError as exc:
                slots.pop('edge_ids',None)
                slots.pop('lane_ids',None)
                return ask(str(exc))
            task.payload = request.model_dump(exclude_none=True)
            return ActionResult()
        operation = slots.get('edit_operation')
        if operation not in LABELS:
            return choices([{'label':label,'updates':{'edit_operation':key}} for key,label in LABELS.items()],
                'operation','请选择路网修改操作：')
        edge_ids = slots.get('edge_ids', [])
        spatial = any(slots.get(key) is not None for key in ('center_lon','center_lat','radius_m'))
        if slots.get('road_name') in catalog.edges and not spatial and not edge_ids:
            edge_ids = [slots['road_name']]
        elif slots.get('road_name') or spatial:
            selection = catalog.search_roads(slots.get('road_name'), edge_ids=edge_ids or None, center_lon=slots.get('center_lon'),
                center_lat=slots.get('center_lat'),radius_m=slots.get('radius_m'))
            if not selection['total']:
                return ask('未找到匹配道路，请补充完整名称，或先查询道路并提供实际 Edge ID。')
            all_exact = selection['exact'] and slots.get('scope_all') is True
            if not edge_ids and (not selection['exact'] or selection['ambiguous']) and not all_exact:
                return choices([{'label':g['label'] + '；Edge ID：' + ', '.join(g['edge_ids']),
                    'updates':{'edge_ids':g['edge_ids']}} for g in selection['groups']], 'roads','请选择具体道路组：')
            edge_ids = selection['edge_ids']
        data = {'operation':operation,'source_file':str(catalog.path), 'source_sha256':catalog.source_sha256}
        relevant = {'set_speed':['edge_ids','lane_ids','speed_kmh'], 'delete_edges':['edge_ids'],
            'set_lane_count':['edge_ids','num_lanes','new_lane_turn'],'set_permissions':['edge_ids','lane_ids','allow','disallow'],
            'set_oneway':['edge_ids','keep_edge_ids'],'crop':['crop_edge_ids'],
            'set_connections':[], 'add_edge':[]}[operation]
        for key in relevant:
            if key in slots:
                data[key] = slots[key]
        if 'edge_ids' in relevant and edge_ids:
            data['edge_ids'] = edge_ids
        if operation == 'crop' and slots.get('crop_bbox'):
            data['bbox'] = slots['crop_bbox']
        if operation == 'set_connections' and slots.get('connections_json'):
            try:data['connections'] = json.loads(slots['connections_json'])
            except ValueError:return ask('请说明要增加还是删除连接，并提供起点和终点的道路及车道编号。')
        if operation == 'add_edge' and slots.get('new_edge_json'):
            try:data['new_edge'] = json.loads(slots['new_edge_json'])
            except ValueError:return ask('请说明新增道路的起点、终点、车道数和限速。')
        from pydantic import ValidationError
        try:model = EditParameters.model_validate(data)
        except ValidationError as exc:
            fields=['.'.join(map(str,item['loc'])) for item in exc.errors(include_input=False)]
            logger.debug('修改计划待补充字段 {}', fields)
            labels = {'from_edge':'起始道路编号','to_edge':'目标道路编号','from_lane':'起始车道编号',
                      'to_lane':'目标车道编号','action':'增加或删除连接','from_junction':'起点路口编号',
                      'to_junction':'终点路口编号','speed_kmh':'限速（公里/小时）','num_lanes':'车道数',
                      'name':'道路名称','geometry':'直线或自定义形状','shape':'道路形状坐标',
                      'bidirectional':'是否双向','id':'道路编号','new_edge':'新增道路信息',
                      'connections':'连接信息','new_lane_turn':'新增车道用途（直行、左转或右转）'}
            tasks = list(dict.fromkeys(labels.get(f.split('.')[-1],f) for f in fields))
            return ask('请补充或修正以下修改参数：'+ '、'.join(tasks)+'。已提供的参数会保留。')
        missing = model.required_missing()
        if missing:
            prompts = {'edge_ids':'请提供道路中文名称或要修改的 Edge ID。',
                'edge_ids_or_lane_ids':'请提供道路中文名称、Edge ID 或 Lane ID。',
                'speed_kmh':'请提供新的限速（公里/小时）。','num_lanes':'请提供新的车道数（整数）。',
                'allow_or_disallow':'请提供允许 allow 或禁止 disallow 的 SUMO 车型列表，例如 ["passenger","bus"]。',
                'keep_edge_ids':'请指定保留方向的 keep_edge_ids。相反方向将删除，不能仅凭名称猜测方向。',
                'bbox_or_crop_edge_ids':'请提供需要保留的 crop_edge_ids，或本地 XY 坐标 crop_bbox=[西,南,东,北]。',
                'connections':'请说明要增加还是删除连接，并提供起点和终点的道路及车道编号。例如，增加从 A0A1 的 0 号车道到 A1A2 的 0 号车道的连接。',
                'new_edge':'请提供新道路的编号、名称、起点与终点路口编号、车道数和限速，并说明单向还是双向、是否采用直线。'}
            return request_input(task, prompts[missing[0]], slot=missing[0],
                                 questions={k: prompts[k] for k in missing})
        # Validate actual targets before presenting confirmation.
        rows = catalog.road_details(model.edge_ids)['matches'] if model.edge_ids else []
        if model.operation=='set_lane_count' and model.new_lane_turn:
            for row in rows:
                if model.num_lanes <= row['num_lanes']:
                    slots.pop('new_lane_turn',None)
                    return ask('指定新增车道用途时，新车道数需要大于当前车道数。请核对车道数。')
                direction={'left':'lL','right':'rR','straight':'s'}[model.new_lane_turn]
                if not any(link.get('from')==row['edge_id'] and link.get('dir') in direction for link in catalog._connections):
                    slots.pop('new_lane_turn',None)
                    return ask('这条道路没有对应方向的出口连接。请重新指定新增车道的转向。')
        if model.lane_ids:
            catalog.lane_details(model.lane_ids)
        payload = model.model_dump(mode='json', exclude_none=True)
        payload.pop('source_file')
        payload.pop('name_overlay',None)
        if record.get('parameters',{}).get('network_type') == 'uploaded':
            try:
                await self.manager.verify_source(state.user_id, network_id, state.current_session_id)
            except (ValueError,OSError) as exc:
                logger.warning('[资源解析] 源路网校验失败，需要用户重新提供，原因 {}',exc)
                slots['upload_role']='source_network'
                return request_input(task, '原路网已变更或无法访问，请重新提供路网文件。',
                                     role='source_network',resource_type='network')
        normalize_directory(slots)
        if slots.get('output_dir'):
            payload['output_dir'] = slots['output_dir']
        task.payload = payload
        task.summary = ('请确认路网修改参数：\n源路网：' + (record.get('filename') or network_id)
                        + '\n' + describe_edit(model, rows)
                        + '\n将生成新版本，保留原路网。')
        if operation == 'set_lane_count' and len(rows) == 1:
            logger.info('[资源解析] 已匹配道路 {}，当前 {} 车道，计划调整为 {} 车道。',
                        rows[0]['edge_id'], rows[0]['num_lanes'], model.num_lanes)
        else:
            logger.info('[资源解析] 已核对源路网及{}目标，指定道路 {} 条，车道 {} 条。',
                        LABELS[operation], len(model.edge_ids), len(model.lane_ids))
        return ActionResult()


class ExecuteNetworkQuery(Action):
    name = 'action_execute_network_query'
    def __init__(self, manager=None): self.manager = manager
    async def run(self, state, action_kwargs):
        slots = state.active_task.slots
        payload = state.active_task.payload
        op = payload['operation']
        if op == 'visualize':
            result = {}
            message = BotMessage(text='可以查看路网图，并缩放、点击道路查看属性。')
        else:
            result = await self.manager.query_network(state.user_id, slots['network_id'], payload,
                                                      session_id=state.current_session_id)
            message = BotMessage(text=render_result(result))
        if op == 'visualize' or slots.get('view') == 'map':
            catalog = await self.manager.source_catalog(state.user_id, slots['network_id'])
            selected = {key: result.get(key) or payload.get(key, [])
                        for key in ('edge_ids', 'lane_ids', 'junction_ids')}
            if payload.get('junction_id'):
                selected['junction_ids'] = [payload['junction_id']]
            view = 'junctions' if selected['junction_ids'] else (
                'edges' if selected['edge_ids'] or selected['lane_ids'] else 'network')
            if op == 'compare':
                view = 'diff'
                selected['other_network_id'] = payload['other_network_id']
            elif op == 'connections':
                view = 'connections'
            message.visualization = dict(network_id=slots['network_id'], operation=view,
                                         expected_source_sha256=catalog.source_sha256,
                                         title='查看路网', stage='actual', **selected)
        return ActionResult(messages=[message])


class SubmitNetworkEdit(Action):
    name = 'action_submit_network_edit'
    def __init__(self, manager=None): self.manager = manager
    async def run(self, state, action_kwargs):
        task = state.active_task
        payload = confirmed_payload(state)
        result = await self.manager.submit_edit(state.user_id, task.slots['network_id'], payload,
            task.action_request_id, session_id=state.current_session_id)
        return ActionResult(messages=[BotMessage(text='已提交路网修改任务，正在处理，请稍等。',
            object=FocusedObject(type='job',id=result['job_id'],title='路网修改任务',
                attributes={'network_id':result['network_id'],'status':result['status']}))])
