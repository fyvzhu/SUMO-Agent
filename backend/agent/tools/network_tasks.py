"""Network queries and edits on verified session resources."""
import json
from backend.domain.messages import FocusedObject
from backend.infrastructure.logging import logger
from backend.domain.validation import validation_issue
from backend.skill_runtime.edit_models import EditParameters
from backend.skill_runtime.registry import task_spec
from backend.skill_runtime.query_models import QueryRequest
from backend.domain.confirmation import confirmed_payload
from backend.domain.output_choice import normalize_directory
from backend.agent.tools.network_source import resolve_network
from backend.domain.interaction import ActionResult, choice_items, ask as request_input


from backend.skill_runtime.operation_labels import EDIT_LABELS as LABELS, QUERY_LABELS


def render_result(result):
    return json.dumps(result, ensure_ascii=False, default=str)


class PrepareNetworkOperation:
    def __init__(self, manager=None):
        self.manager = manager

    async def run(self, state):
        if self.manager is None:
            raise ValueError('Network service is not configured')
        task, slots = state.active_task, state.active_task.slots
        def ask(constraint, key='requirement'):
            return request_input(task, constraint, slot=key)

        def choices(items, kind, constraint):
            return request_input(task, constraint, items=items, slot=kind)

        key = task_spec(task.kind).selector
        labels = QUERY_LABELS if task.kind == 'network_query' else LABELS
        operation = slots.get(key)
        if operation not in labels:
            return choices(choice_items(key, labels), key, '路网查询操作' if key == 'query_action' else '路网修改操作')
        record = await resolve_network(state, self.manager)
        if not record:
            return ActionResult()
        network_id = record['id']
        try:
            catalog = await self.manager.source_catalog(state.user_id, network_id)
        except ValueError as exc:
            logger.warning('[资源解析] 路网 {} 暂时不可用，原因 {}',network_id,str(exc))
            slots.pop('network_id', None)
            return ask('源路网不可读')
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
                    return ask('参考地点歧义，完整地点或 center_lon、center_lat 和 radius_m')
            if not slots.get('radius_m'):
                return ask('参考地点半径 radius_m（米）')
        if task.kind == 'network_query':
            if operation == 'search_roads' and not slots.get('edge_ids') and not slots.get('radius_m'):
                turn = state.pending_turn
                if turn:
                    phrase = turn.user_message.text or ''
                    literal = catalog.exact_search_name(phrase, slots.get('road_name'))
                    if literal and literal != slots.get('road_name'):
                        slots['road_name'] = literal
                        task.parameter_sources['road_name'] = dict(
                            event=turn.user_message.message_id, kind='catalog_literal', excerpt=literal)
                        logger.info('[查询复核] 已由用户原文和当前路网核实完整道路名称')
            data = {k:v for k,v in slots.items() if k in QueryRequest.model_fields and k != 'operation'}
            data['operation'] = operation
            if operation == 'compare':
                other = await resolve_network(state, self.manager, 'comparison_network')
                if not other:
                    return ActionResult()
                data['other_network_id'] = other['id']
            if operation in {'road_details','lane_details'} and not (slots.get('road_name') or slots.get('edge_ids') or slots.get('lane_ids')):
                return ask('道路名、Edge ID 或 Lane ID')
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
        edge_ids = slots.get('edge_ids', [])
        spatial = any(slots.get(key) is not None for key in ('center_lon','center_lat','radius_m'))
        if slots.get('road_name') in catalog.edges and not spatial and not edge_ids:
            edge_ids = [slots['road_name']]
        elif slots.get('road_name') or spatial:
            selection = catalog.search_roads(slots.get('road_name'), edge_ids=edge_ids or None, center_lon=slots.get('center_lon'),
                center_lat=slots.get('center_lat'),radius_m=slots.get('radius_m'))
            if not selection['total']:
                return ask('无匹配道路，完整道路名称或 Edge ID')
            all_exact = selection['exact'] and slots.get('scope_all') is True
            if not edge_ids and (not selection['exact'] or selection['ambiguous']) and not all_exact:
                return choices([{'label':g['label'] + '；Edge ID：' + ', '.join(g['edge_ids']),
                    'updates':{'edge_ids':g['edge_ids']}} for g in selection['groups']], 'roads','同名道路组')
            edge_ids = selection['edge_ids']
        data = {'operation':operation,'source_file':str(catalog.path), 'source_sha256':catalog.source_sha256}
        relevant = {'set_speed':['edge_ids','lane_ids','speed_kmh'], 'delete_edges':['edge_ids'],
            'set_lane_count':['edge_ids','num_lanes','new_lane_turn'],'set_permissions':['edge_ids','lane_ids','allow','disallow','permission_mode'],
            'set_oneway':['edge_ids','keep_edge_ids'],'crop':['crop_edge_ids'],
            'set_connections':[], 'add_edge':[]}[operation]
        for key in relevant:
            if key in slots:
                data[key] = slots[key]
        if 'edge_ids' in relevant and edge_ids:
            data['edge_ids'] = edge_ids
        rows = None
        change = task.constraints.get('lane_change')
        if operation == 'set_lane_count' and change and edge_ids:
            rows = catalog.road_details(edge_ids)['matches']
            counts = {row['num_lanes'] for row in rows}
            if len(counts) != 1:
                return ask('目标道路的原车道数不一致，请指定统一的目标车道数或缩小范围', 'num_lanes')
            base = counts.pop()
            data['num_lanes'] = slots['num_lanes'] = base + change['delta']
            task.parameter_sources['num_lanes'] = dict(**change, kind='relative', base=base,
                                                       normalized_value=data['num_lanes'])
        if operation == 'crop' and slots.get('crop_bbox'):
            data['bbox'] = slots['crop_bbox']
        if operation == 'set_connections' and slots.get('connections_json'):
            try:data['connections'] = json.loads(slots['connections_json'])
            except ValueError:return ask('增删连接、起终点道路及车道编号')
        if operation == 'add_edge' and slots.get('new_edge_json'):
            try:data['new_edge'] = json.loads(slots['new_edge_json'])
            except ValueError:return ask('新增道路起点、终点、车道数和限速')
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
            issues = [dict(field=field or operation, code=item['type'], detail=item['msg'][:160])
                      for field, item in zip(fields, exc.errors(include_input=False, include_url=False))]
            return request_input(task, '、'.join(filter(None,tasks)) or labels[operation],
                                 slot='requirement', validation_errors=issues, validation=validation_issue(exc))
        missing = model.required_missing()
        if missing:
            from backend.skill_runtime.operation_labels import field_name
            requirements = {k: field_name(k) for k in missing}
            restrictions = {
                'edge_ids': '道路中文名称或 Edge ID', 'edge_ids_or_lane_ids':'道路名称、Edge ID 或 Lane ID',
                'speed_kmh': '限速（公里/小时）','num_lanes':'车道数（整数）',
                'allow_or_disallow':'允许或禁止的 SUMO 车型列表',
                'keep_edge_ids':'保留方向的道路编号，反向道路将删除',
                'bbox_or_crop_edge_ids':'保留道路或本地 XY 边界框',
                'connections':'增删连接、起终点道路及车道编号',
                'new_edge':'道路编号、名称、起终路口、车道数、限速、单双向、几何形状'}
            requirements.update({k: restrictions[k] for k in missing if k in restrictions})
            return request_input(task, requirements[missing[0]], slot=missing[0], questions=requirements)
        # Validate actual targets before presenting confirmation.
        if rows is None:
            rows = catalog.road_details(model.edge_ids)['matches'] if model.edge_ids else []
        if model.operation=='set_lane_count' and model.new_lane_turn:
            for row in rows:
                if model.num_lanes <= row['num_lanes']:
                    slots.pop('new_lane_turn',None)
                    return ask('新增车道数量必须大于原数量')
                direction={'left':'lL','right':'rR','straight':'s'}[model.new_lane_turn]
                if not any(link.get('from')==row['edge_id'] and link.get('dir') in direction for link in catalog._connections):
                    slots.pop('new_lane_turn',None)
                    return ask('新增车道转向缺少出口连接')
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
                return request_input(task, '原路网变更或不可访问',
                                     role='source_network',resource_type='network')
        normalize_directory(slots)
        if slots.get('output_dir'):
            payload['output_dir'] = slots['output_dir']
        task.payload = payload
        if operation == 'set_lane_count' and len(rows) == 1:
            logger.info('[资源解析] 已匹配道路 {}，当前 {} 车道，计划调整为 {} 车道。',
                        rows[0]['edge_id'], rows[0]['num_lanes'], model.num_lanes)
        else:
            logger.info('[资源解析] 已核对源路网及{}目标，指定道路 {} 条，车道 {} 条。',
                        LABELS[operation], len(model.edge_ids), len(model.lane_ids))
        return ActionResult()


async def query_network(manager, state, payload):
    result = await manager.query_network(
        state.user_id, state.active_task.slots['network_id'], payload,
        session_id=state.current_session_id,
    )
    totals = {k:result[k] for k in ('edge_count','junction_count','lane_count') if k in result}
    if payload['operation'] == 'connections' and 'groups' not in result:
        totals['connection_count'] = result['total']
    return result, ActionResult(text=render_result(result), totals=totals)


class ExecuteNetworkQuery:
    def __init__(self, manager=None): self.manager = manager
    async def run(self, state):
        slots = state.active_task.slots
        payload = state.active_task.payload
        op = payload['operation']
        if op == 'visualize':
            result = {}
            message = ActionResult(text='路网图')
        else:
            result, message = await query_network(self.manager, state, payload)
        if op == 'visualize' or slots.get('view') == 'map':
            catalog = await self.manager.source_catalog(state.user_id, slots['network_id'])
            selected = {key: result.get(key) or payload.get(key, [])
                        for key in ('edge_ids', 'lane_ids', 'junction_ids')}
            if payload.get('junction_id'):
                selected['junction_ids'] = [payload['junction_id']]
            view = 'junctions' if selected['junction_ids'] else (
                'edges' if selected['edge_ids'] or selected['lane_ids'] else 'network')
            if op == 'visualize' and view == 'network':
                summary = catalog.summary()
                message.totals = {k:summary[k] for k in ('edge_count', 'junction_count', 'lane_count')}
            if op == 'compare':
                view = 'diff'
                selected['other_network_id'] = payload['other_network_id']
            elif op == 'connections':
                view = 'connections'
            message.visualization = dict(network_id=slots['network_id'], operation=view,
                                         expected_source_sha256=catalog.source_sha256,
                                         title='查看路网', stage='actual', **selected)
        return message


class SubmitNetworkEdit:
    def __init__(self, manager=None): self.manager = manager
    async def run(self, state):
        task = state.active_task
        payload = confirmed_payload(state)
        result = await self.manager.submit_edit(state.user_id, task.slots['network_id'], payload,
            task.action_request_id, session_id=state.current_session_id)
        return ActionResult(object=FocusedObject(type='job',id=result['job_id'],title='路网修改任务',
                attributes={'network_id':result['network_id'],'status':result['status']}))
