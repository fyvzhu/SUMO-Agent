"""One demand Flow selects seven Skills while preserving E_Agent task lifecycle."""
import json
from backend.task.action.base import Action,ActionResult
from backend.domain.messages import BotMessage,FocusedObject
from backend.skill_runtime.traffic_models import TrafficRequest,METHOD_LABELS,ROLE_LABELS
from backend.infrastructure.logging import logger
from backend.task.flow.parameters import explicit_confirmation
from .network_operations import digest
from .session_scope import session_scope
from backend.task.flow.output import output_summary, output_directory_error
from backend.simulation.output_paths import OutputDirectoryError

PROMPTS={'method':'请选择车流生成方式：','network_id':'请发送右侧需要使用的路网，或提供完整路网文件名。',
    'traffic_level':'请选择车流程度：\n1、轻\n2、中\n3、重\n默认生成一小时车流；也可直接指定车辆总数或小时流率。',
    'origin':'请提供起点道路的完整 Edge ID；中文道路名存在多个方向时需明确具体路段。',
    'destination':'请提供终点道路的完整 Edge ID。'}
FILE_PROMPTS={
    'od_data':'请上传经纬度 OD CSV：origin_lon、origin_lat、destination_lon、destination_lat，以及逐车 depart，或聚合 begin、end、vehicle_count。默认 WGS84。',
    'zones':'请上传交通分区 TAZ XML、带唯一分区ID的 GeoJSON，或完整 Shapefile ZIP。需保留各区几何，不能只提供总范围。',
    'od_matrix':'请上传分区 OD CSV：origin_zone、destination_zone、begin、end、vehicle_count；也可上传 SUMO tazRelation XML。编号需与分区一致。',
    'inflows':'请上传入口流量 CSV：source_edge、begin、end，以及 vehicle_count 或 rate_vph。转向比例还需要入口流量。',
    'turns':'请上传转向比例 CSV：from_edge、to_edge、begin、end、probability（0–1）；也可上传 SUMO turns XML。每入口每时段比例之和需为1。',
    'counts':'请上传计数 CSV：edge_id、begin、end、count；若按检测器编号记录，提供 detector_id、begin、end、count，并另上传检测器映射。dfrouter 使用原生分钟测量格式。',
    'detectors':'请上传检测器映射 CSV：detector_id、edge_id、lane_id、pos_m；也可上传 detectorDefinition XML。',
    'gps':'请上传轨迹 CSV：vehicle_id、timestamp、lon、lat；timestamp 为仿真秒，实际日期请同时指定含时区的 time_origin。默认 WGS84。',
    'route_pool':'请上传包含候选路线的 SUMO ROU 文件，或发送右侧已有车流作为候选路线池。'}

def explicit_resource_bindings(text):
    """Structured resource references are data, not strings the LLM must recopy.

    Interpret neither commands nor intent here. Only use explicitly supplied,
    typed resource fields once the planner has selected this business Flow.
    """
    start=(text or '').find('{')
    if start<0:return {}
    try:
        raw,_=json.JSONDecoder().raw_decode(text[start:])
        if not isinstance(raw,dict):return {}
        data={key:raw[key] for key in ('network_id','inputs') if key in raw}
        return TrafficRequest.model_validate(data).model_dump(include=set(data),exclude_none=True)
    except (ValueError,TypeError):return {}

class PrepareTraffic(Action):
    name='action_prepare_traffic'
    def __init__(self,manager=None):self.manager=manager
    async def run(self,state,action_kwargs):
        task=state.active_task;s=task.slots;s.pop('_traffic_ready',None);s.pop('_next_upload_role',None)
        def ask(text,choices=None):
            s['_question']=text
            if choices:s['_choices']=choices
            return ActionResult()
        if s.get('_choices') and (index:=s.pop('selection_index',None)) is not None:
            choices=s.pop('_choices')
            if not 1<=index<=len(choices):return ask('请选择有效编号。',choices)
            s.update(choices[index-1]['updates'])
        method=s.get('method')
        if not method:return ask(PROMPTS['method']+'\n'+'\n'.join(f'{i}、{v}' for i,v in enumerate(METHOD_LABELS.values(),1)),
            [{'updates':{'method':key}} for key in METHOD_LABELS])
        binding=explicit_resource_bindings(state.pending_turn.user_message.text)
        if binding.get('network_id'):
            if s.get('network_id')!=binding['network_id']:logger.warning('Traffic resource identifier restored from explicit user JSON')
            s['network_id']=binding['network_id'];s.pop('network_reference',None)
        if 'inputs' in binding:s['inputs']={**s.get('inputs',{}),**binding['inputs']}
        reference=s.get('network_reference') or s.get('network_id')
        if not reference and state.focused_object and state.focused_object.type=='network':reference=state.focused_object.id
        if reference:
            matches=await self.manager.matching_networks(state.user_id,reference,**session_scope(self.manager,state))
        else:matches=await self.manager.list_networks(state.user_id,**session_scope(self.manager,state))
        if len(matches)!=1:
            if not matches:return ask('未找到本会话中的目标路网。请先生成路网，或发送右侧路网。')
            return ask('请选择需要生成车流的路网：\n'+'\n'.join(f"{i}、{n.get('filename') or n['id']}" for i,n in enumerate(matches,1)),
                [{'updates':{'network_id':n['id'],'network_reference':n['id']}} for n in matches])
        record=matches[0];s['network_id']=record['id'];s.pop('network_reference',None)
        if s.get('upload_role'):
            role=s['upload_role'];s['_next_upload_role']=role;return ask(FILE_PROMPTS[role])
        directory_text=output_summary(s,state.current_session_id)
        data={k:v for k,v in s.items() if k in TrafficRequest.model_fields and k!='source_sha256'}
        try:request=TrafficRequest.model_validate(data)
        except ValueError as exc:return ask('车流参数需要修正：'+str(exc))
        missing=request.required_missing()
        if missing:
            key=missing[0]
            if key.startswith('inputs.'):
                role=key[7:];s['_next_upload_role']=role;return ask(FILE_PROMPTS[role])
            if key=='traffic_level':return ask(PROMPTS[key],[{'updates':{'traffic_level':v}} for v in ('light','medium','heavy')])
            return ask(PROMPTS.get(key,'请补充参数：'+key))
        try:
            catalog=await self.manager.source_catalog(state.user_id,record['id'])
            files=await self.manager.traffic_input_files(state.user_id,request.inputs,state.current_session_id)
            from backend.infrastructure.sumo.traffic_preflight import preflight
            await preflight(request,files,catalog)
        except ValueError as exc:
            logger.warning('Traffic collection rejected method={} reason={}',method,str(exc))
            # Permit replacing whichever input the last user supplied without losing other roles.
            if request.inputs:s['_next_upload_role']=getattr(exc,'role',next(reversed(request.inputs)))
            return ask('车流参数或文件需要修正：'+str(exc))
        payload={**request.model_dump(mode='json',exclude_none=True),'source_sha256':catalog.source_sha256}
        s['_traffic_payload']=payload;s['_traffic_ready']=True
        task.summary_fingerprint=digest(payload);task.summary_turn_id=state.pending_turn.user_message.message_id
        quantity=(f'总车辆数 {request.vehicle_count}' if request.vehicle_count is not None else f'小时流率 {request.rate_vph}' if request.rate_vph is not None
            else '程度 '+{'light':'轻','medium':'中','heavy':'重'}[request.traffic_level] if request.traffic_level else '按输入数据的记录和计数')
        names=[ROLE_LABELS[k] for k in request.inputs]
        vehicle_label='按原生PKW/LKW数据分别生成乘用车和货车' if method=='detector' and request.engine=='dfrouter' else request.vehicle_class
        s['_question']=(f"请确认车流生成参数：\n路网：{record.get('filename') or record['id']}\n方式：{METHOD_LABELS[method]}\n"
            f'时段：{request.begin:g}–{request.end:g} 秒；车型：{vehicle_label}\n{quantity}'
            + ('\n边界随机；'+('固定总数，随机出发时刻' if request.vehicle_count is not None else '默认泊松发车，实际数量会围绕预期数量波动') if method=='random' else '')
            + ('\n输入：'+'、'.join(names) if names else '')+'\n'+directory_text)
        logger.info('Traffic summary prepared method={} source={} inputs={}',method,record['id'],list(request.inputs))
        return ActionResult()

class ConfirmTraffic(Action):
    name='action_confirm_traffic'
    def __init__(self,manager=None):self.manager=manager
    async def run(self,state,action_kwargs):
        task=state.active_task;answer=explicit_confirmation(state.pending_turn.user_message.text)
        if answer is False:state.end_active_task();return ActionResult(messages=[BotMessage(text='已取消车流生成。')])
        if answer is not True or task.summary_turn_id==state.pending_turn.user_message.message_id:return ActionResult(messages=[BotMessage(text=task.slots['_question'])])
        payload=task.slots.get('_traffic_payload')
        if not payload or digest(payload)!=task.summary_fingerprint:raise ValueError('车流参数已变化，请重新确认')
        try:
            result=await self.manager.submit_traffic(state.user_id,payload,task.action_request_id or state.pending_turn.user_message.message_id,**session_scope(self.manager,state))
        except OutputDirectoryError as exc:
            return ActionResult(messages=[BotMessage(text=output_directory_error(task, exc))])
        task.slots['_traffic_submitted']=True
        return ActionResult(messages=[BotMessage(text='已提交车流生成任务，正在处理，请稍等。',object=FocusedObject(type='job',id=result['id'],title='车流生成任务',attributes={'network_id':result['network_id'],'status':result['status']}))])
