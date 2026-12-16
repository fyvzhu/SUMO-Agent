"""A single clock and task restoration boundary for turns, uploads and job events."""

import time
from backend.infrastructure.logging import logger
from backend.skill_runtime.operation_labels import field_name
from .confirmation import invalidate_confirmation


def expired(session, now):
    return session.closed_at is not None or now - session.last_activity_at > 3600


def prepare_session(state, now=None):
    now = time.time() if now is None else now
    session = state.current_session()
    if session is None:
        state.start_session()
    elif expired(session, now):
        state.expire_session(now)
        logger.bind(session_id=state.current_session_id).info(
            '[会话切换] 原会话已关闭或空闲超时，已启用新会话，空闲 {:.0f} 秒。',
            now - session.last_activity_at)
    else:
        session.last_activity_at = now


def restore(state, flows, policies, flow_id=None, task_id=None):
    if not state.resumed_active_task(flow_id, task_id):
        return False
    task = state.active_task
    flow = flows.get_flow_by_id(task.flow_id)
    if not flow:
        raise ValueError('Paused flow is no longer registered')
    state.end_active_system_task()
    invalidate_confirmation(task)
    policy = policies.get(flow)
    if policy and hasattr(policy, 'on_resume'):
        policy.on_resume(state, flow)
    logger.info('[任务恢复] 已恢复挂起的{}流程，沿用已收集参数并重新核对任务状态。', flow.name or flow.id)
    return True


def link_dependency(state, flow, messages):
    if not state.paused_tasks or not flow.produces:
        return
    parent = state.paused_tasks[-1]
    request = parent.interaction
    if request.get('kind') != 'resource' or request.get('resource_type') != flow.produces:
        return
    job = next((m.object for m in messages if m.object and m.object.type == 'job'), None)
    if job:
        parent.waiting_job = dict(job_id=job.id, role=request['role'], resource_type=flow.produces)
        logger.bind(job_id=job.id).info('[等待资源] 已关联前置任务，待所需资源 {} 就绪后继续处理。', field_name(request['role']))
