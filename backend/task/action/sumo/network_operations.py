"""Staged query/edit actions using the existing collect and confirmation engine."""
import hashlib
import json
from backend.domain.messages import BotMessage, FocusedObject
from backend.infrastructure.logging import logger
from backend.skill_runtime.edit_models import EditParameters
from backend.skill_runtime.query_models import QueryRequest
from backend.task.action.base import Action, ActionResult
from backend.task.flow.parameters import explicit_confirmation
from .session_scope import session_scope
from backend.task.flow.output import output_summary, output_directory_error
from backend.simulation.output_paths import OutputDirectoryError


LABELS = {'set_speed':'修改道路限速','delete_edges':'删除道路','set_lane_count':'修改车道数',
    'set_permissions':'修改通行权限','set_oneway':'双向改为单向','set_connections':'修改车道连接',
    'crop':'裁剪路网','add_edge':'增加道路'}
QUERY_LABELS={'summary':'路网整体概况','search_roads':'查找道路','road_details':'道路详情与限速',
    'search_junctions':'查询路口','lane_details':'查询车道','connections':'查询连接','compare':'对比路网版本','validate':'检查路网','visualize':'查看路网图'}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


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
        slots.pop('_operation_ready', None)
        def ask(text):
            slots['_question'] = text
            return ActionResult()
        def choices(items, kind, text):
            slots['_choices'] = {'kind':kind,'items':items}
            return ask(text + '\n' + '\n'.join(f"{i}、{v['label']}" for i,v in enumerate(items,1)))
        pending = slots.get('_choices')
        index = slots.pop('selection_index', None)
        if pending and index is not None:
            if not 1 <= index <= len(pending['items']):
                return ask('请选择有效编号。')
            item = pending['items'][index-1]
            slots.update(item['updates'])
            slots.pop('_choices', None)
        network_id = slots.get('network_reference') or slots.get('network_id') or slots.get('network_name')
        if network_id:
            matching=await self.manager.matching_networks(state.user_id,network_id,**session_scope(self.manager,state))
            if len(matching)>1:
                return choices([{'label':f"{n.get('filename') or n.get('name') or n['id']}（{n['id']}）",
                    'updates':{'network_id':n['id'],'network_reference':n['id']}} for n in matching],
                    'network','找到多个同名路网，请选择：')
            if not matching:
                return ask(f'未找到你拥有的路网“{network_id}”。请提供完整输出文件名，或点击右侧对应路网。')
            network_id=matching[0]['id']
            record=matching[0]
            slots['_network_aliases']=[value for value in (record['id'],record.get('filename'),record.get('name'),
                record.get('parameters',{}).get('network_name')) if value]
            logger.info('Network reference resolved reference={} network_id={}',
                slots.get('network_reference') or slots.get('network_id') or slots.get('network_name'),network_id)
            slots.pop('network_reference',None)
            slots.pop('network_name',None)
        if not network_id and state.focused_object and state.focused_object.type == 'network':
            network_id = state.focused_object.id
        if not network_id:
            networks = await self.manager.list_networks(state.user_id,**session_scope(self.manager,state))
            if not networks:
                return ask('当前没有可用路网，请先生成路网。')
            if len(networks) > 1:
                return choices([{'label':f"{n.get('filename') or n.get('name') or n['parameters'].get('network_name','路网')}（{n['id']}）",
                    'updates':{'network_id':n['id']}} for n in networks], 'network','请选择需要操作的路网：')
            network_id = networks[0]['id']
        slots['network_id'] = network_id
        try:
            catalog = await self.manager.source_catalog(state.user_id, network_id)
        except ValueError as exc:
            logger.warning('Network artifact unavailable network_id={} detail={}',network_id,str(exc))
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
                    logger.warning('Network location unresolved; refusing unrestricted selection')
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
            if operation == 'compare' and not data.get('other_network_id'):
                return ask('请提供要对比的另一个路网编号。')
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
            slots['_query_payload'] = request.model_dump(exclude_none=True)
            slots['_operation_ready'] = True
            return ActionResult()
        operation = slots.get('edit_operation')
        if operation not in LABELS:
            return choices([{'label':label,'updates':{'edit_operation':key}} for key,label in LABELS.items()],
                'operation','请选择路网修改操作：')
        edge_ids = slots.get('edge_ids', [])
        spatial = any(slots.get(key) is not None for key in ('center_lon','center_lat','radius_m'))
        if slots.get('road_name') or spatial:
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
            'set_lane_count':['edge_ids','num_lanes'],'set_permissions':['edge_ids','lane_ids','allow','disallow'],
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
            except ValueError:return ask('连接参数不是有效 JSON，请提供 connections_json 数组。')
        if operation == 'add_edge' and slots.get('new_edge_json'):
            try:data['new_edge'] = json.loads(slots['new_edge_json'])
            except ValueError:return ask('新增道路参数不是有效 JSON，请提供 new_edge_json 对象。')
        from pydantic import ValidationError
        try:model = EditParameters.model_validate(data)
        except ValidationError as exc:
            fields=['.'.join(map(str,item['loc'])) for item in exc.errors(include_input=False)]
            logger.info('Edit draft needs fields={}',fields)
            return ask('请补充或修正以下修改参数：'+ '、'.join(fields)+'。已提供的参数会保留。')
        missing = model.required_missing()
        if missing:
            prompts = {'edge_ids':'请提供道路中文名称或要修改的 Edge ID。',
                'edge_ids_or_lane_ids':'请提供道路中文名称、Edge ID 或 Lane ID。',
                'speed_kmh':'请提供新的限速（公里/小时）。','num_lanes':'请提供新的车道数（整数）。',
                'allow_or_disallow':'请提供允许 allow 或禁止 disallow 的 SUMO 车型列表，例如 ["passenger","bus"]。',
                'keep_edge_ids':'请指定保留方向的 keep_edge_ids。相反方向将删除，不能仅凭名称猜测方向。',
                'bbox_or_crop_edge_ids':'请提供需要保留的 crop_edge_ids，或本地 XY 坐标 crop_bbox=[西,南,东,北]。',
                'connections':'请提供 connections_json：[{"from_edge":"实际ID","to_edge":"实际ID","from_lane":0,"to_lane":0,"action":"add或delete"}]。',
                'new_edge':'请提供 new_edge_json，包含 id、from_junction、to_junction、num_lanes、speed_kmh、name、geometry="straight"（明确使用直线）或 shape，以及 bidirectional 布尔值。可先查询路口 ID。'}
            return ask(prompts[missing[0]])
        # Validate actual targets before presenting confirmation.
        if model.edge_ids:
            catalog.road_details(model.edge_ids)
        if model.lane_ids:
            catalog.lane_details(model.lane_ids)
        payload = model.model_dump(mode='json', exclude_none=True)
        payload.pop('source_file')
        payload.pop('name_overlay',None)
        directory_text=output_summary(slots,state.current_session_id)
        if slots.get('output_dir'):payload['output_dir']=slots['output_dir']
        slots['_edit_payload'] = payload
        slots['_operation_ready'] = True
        task.summary_fingerprint = digest(payload)
        task.summary_turn_id = state.pending_turn.user_message.message_id
        slots['_question'] = ('请确认路网修改：\n源路网：' + network_id + '\n操作：' + LABELS[operation]
            + ('\n修改前：' + json.dumps([{key:row[key] for key in ('edge_id','name','from','to','num_lanes','speed_kmh')}
                for row in catalog.road_details(model.edge_ids)['matches']],ensure_ascii=False) if model.edge_ids else '')
            + '\n' + json.dumps({k:v for k,v in payload.items() if v not in (None,[]) and k not in {'operation','source_sha256','vehicle_classes','output_dir'}}, ensure_ascii=False)
            + '\n将生成新版本，保留原路网。'
            + '\n' + directory_text)
        logger.info('Edit preview source={} operation={} edges={}', network_id, operation, len(model.edge_ids))
        return ActionResult()


class ExecuteNetworkQuery(Action):
    name = 'action_execute_network_query'
    def __init__(self, manager=None): self.manager = manager
    async def run(self, state, action_kwargs):
        slots = state.active_task.slots
        if slots['_query_payload']['operation']=='visualize':
            catalog=await self.manager.source_catalog(state.user_id,slots['network_id'])
            selected = slots['_query_payload']
            return ActionResult(messages=[BotMessage(text='可以查看路网图，并缩放、点击道路查看属性。',
                visualization={'network_id':slots['network_id'],'operation':'edges' if selected.get('edge_ids') else 'network',
                    'edge_ids':selected.get('edge_ids',[]),'lane_ids':selected.get('lane_ids',[]),
                    'expected_source_sha256':catalog.source_sha256,'title':'查看路网','stage':'actual'})])
        result = await self.manager.query_network(state.user_id, slots['network_id'], slots['_query_payload'])
        return ActionResult(messages=[BotMessage(text=render_result(result))])


class ConfirmNetworkEdit(Action):
    name = 'action_confirm_network_edit'
    def __init__(self, manager=None): self.manager = manager
    async def run(self, state, action_kwargs):
        task = state.active_task
        answer = explicit_confirmation(state.pending_turn.user_message.text)
        if answer is False:
            state.end_active_task()
            return ActionResult(messages=[BotMessage(text='已取消路网修改。')])
        if answer is not True or task.summary_turn_id == state.pending_turn.user_message.message_id:
            return ActionResult(messages=[BotMessage(text=task.slots['_question'])])
        payload = task.slots.get('_edit_payload')
        if not payload or digest(payload) != task.summary_fingerprint:
            raise ValueError('修改参数已变化，请重新确认。')
        try:
            result = await self.manager.submit_edit(state.user_id, task.slots['network_id'], payload,
                task.action_request_id or state.pending_turn.user_message.message_id,**session_scope(self.manager,state))
        except OutputDirectoryError as exc:
            return ActionResult(messages=[BotMessage(text=output_directory_error(task, exc))])
        except ValueError:
            logger.exception('Edit submission rejected; source or confirmed parameters no longer valid')
            state.end_active_task()
            return ActionResult(messages=[BotMessage(text='路网版本或修改参数已变化，本次未提交修改。请重新查询路网并确认修改范围。')])
        task.action_request_id = state.pending_turn.user_message.message_id
        task.slots['_edit_submitted'] = True
        return ActionResult(messages=[BotMessage(text='已提交路网修改任务，正在处理，请稍等。',
            object=FocusedObject(type='job',id=result['job_id'],title='路网修改任务',
                attributes={'network_id':result['network_id'],'status':result['status']}))])
