"""Message-local upload controls and server-verified network file binding."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json

from backend.domain.messages import BotMessage

FILE_MODES = frozenset({"polygon", "od_extent", "taz_extent"})
UPLOAD_STEPS = {'polygon': 'collect_polygon_upload', 'od_extent': 'collect_od_upload',
                'taz_extent': 'collect_taz_upload'}


def upload_for_history(control) -> dict | None:
    """Hide old mode-menu controls; retain consumed file prompts with current copy."""
    if isinstance(control,dict) and control.get('traffic_role'):
        return {**control,'label':'上传相关文件'}
    if not isinstance(control, dict) or control.get('area_mode') not in FILE_MODES:
        return None
    return {**control, 'label': '上传相关文件'}


def upload_control(state) -> dict | None:
    task = state.active_task
    if task and task.flow_id=='traffic_generation' and task.step_id=='collect' and task.slots.get('_next_upload_role'):
        role=task.slots['_next_upload_role']
        token=hashlib.sha256(json.dumps([task.task_id,role,task.slots.get('inputs',{}),state.current_session_id],sort_keys=True).encode()).hexdigest()
        return {'task_id':token,'label':'上传相关文件','accept':'.csv,.xml,.geojson,.json,.zip','traffic_role':role}
    if (task is None or task.flow_id != "real_network_generation"
            or task.slots.get("network_type", "real") != "real"):
        return None
    mode = task.slots.get("area_mode")
    # collect_upload is retained for already persisted pre-upgrade file prompts.
    if mode not in FILE_MODES or task.step_id not in {UPLOAD_STEPS[mode], 'collect_upload'}:
        return None
    token = hashlib.sha256(json.dumps([task.task_id, mode, task.step_id, task.slots.get('_upload_revision', 0)],
                                     separators=(",", ":")).encode("utf-8")).hexdigest()
    accept = {'polygon': '.geojson,.json', 'od_extent': '.csv', 'taz_extent': '.geojson,.json,.zip'}[mode]
    return {"task_id": token, "label": "上传相关文件", "accept": accept, "area_mode": mode}


async def handle_uploaded_object(engine, state, user_message) -> list[BotMessage]:
    obj = user_message.object
    control = upload_control(state)
    if (obj is None or obj.type != "upload" or not control
            or obj.attributes.get("task_id") != control["task_id"]):
        raise ValueError("上传按钮已失效，请使用当前任务消息下的上传按钮。")
    if user_message.sender_id != state.sender_id:
        raise ValueError("上传文件不属于当前用户。")
    store = getattr(engine.job_manager, "upload_store", None)
    if store is None:
        raise ValueError("当前上传服务不可用。")
    task = state.active_task
    if task.flow_id=='traffic_generation':
        descriptor=await asyncio.to_thread(store.get_input,state.sender_id,obj.id,state.current_session_id)
        role=control['traffic_role']
        if descriptor['role']!=role:raise ValueError('文件角色与当前收集要求不一致')
        flow=engine.task_handler.flows.get_flow_by_id(task.flow_id)
        policy=engine.task_handler.processor.policies.get(flow)
        policy.apply_updates(state,flow,{'inputs':{role:'upload:'+obj.id}},engine.task_handler.processor,engine.task_handler.flows)
        messages=await engine.task_handler.handle(state,commands=[])
        return [BotMessage(text=f"已接收{descriptor['name']}，共{descriptor['records']}条记录。"),*messages]
    descriptor = await asyncio.to_thread(store.get, state.sender_id, obj.id, task.task_id)
    mode = task.slots.get("area_mode")
    if mode not in descriptor["available_modes"]:
        raise ValueError("文件类型不适用于当前区域模式，请更换文件或区域模式。")
    processor, flows = engine.task_handler.processor, engine.task_handler.flows
    flow = flows.get_flow_by_id(task.flow_id)
    policy = processor.policies.get(flow)
    if policy is None:
        raise ValueError("当前任务不支持上传文件。")
    snapshot = copy.deepcopy((state.active_task, state.active_system_task))
    try:
        task.slots["_upload_descriptor"] = descriptor
        task.slots.pop("zone_ids", None)
        updates = {"network_type": "real", "area_mode": mode, "upload_id": descriptor["id"], "bbox": descriptor["bbox"]}
        policy.apply_updates(state, flow, updates, processor, flows)
        messages = await engine.task_handler.handle(state, commands=[])
    except Exception:
        state.active_task, state.active_system_task = snapshot
        raise
    text = (f"已解析文件 {descriptor['name']}，共 {descriptor['feature_count']} 条记录；"
            f"范围为 WGS84 外包矩形 {descriptor['bbox']}（不表示精确裁剪）。")
    return [BotMessage(text=text), *messages]
