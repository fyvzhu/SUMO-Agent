"""Bind right-sidebar assets with server-verified role and session ownership."""
import asyncio
from backend.domain.messages import BotMessage

async def handle_traffic_object(engine,state,obj):
    manager=engine.job_manager;task=state.active_task
    if obj.type=='demand_input':
        try:record=await asyncio.to_thread(manager.upload_store.get_input,state.sender_id,obj.id,state.current_session_id)
        except (ValueError,AttributeError):return [BotMessage(text='找不到此会话中的输入资源。')]
        role,reference=record['role'],'upload:'+obj.id
    else:
        record=await manager.get_network(state.sender_id,obj.id,session_id=state.current_session_id)
        if not record or record['parameters'].get('network_type')!='traffic':return [BotMessage(text='找不到此会话中的车流资源。')]
        role,reference='route_pool','resource:'+obj.id
    if not task or task.flow_id!='traffic_generation':
        return [BotMessage(text='该资源可用于车流生成，请先说明希望使用的车流生成方式。')]
    flow=engine.task_handler.flows.get_flow_by_id(task.flow_id)
    policy=engine.task_handler.processor.policies.get(flow)
    policy.apply_updates(state,flow,{'inputs':{role:reference}},engine.task_handler.processor,engine.task_handler.flows)
    return [BotMessage(text='已选择输入资源：'+(record.get('filename') or record.get('name') or obj.id)),
        *await engine.task_handler.handle(state,commands=[])]
