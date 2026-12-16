"""A confirmation belongs to one task instance, message, payload and resource revision."""

from hashlib import sha256
import json

from backend.infrastructure.logging import logger
from .output import output_summary, CONFIRMATION_GUIDANCE
from .parameters import explicit_confirmation


def invalidate_confirmation(task):
    task.summary_fingerprint = task.summary_turn_id = None
    task.confirmed_fingerprint = task.action_request_id = None
    task.payload = {}
    task.summary = ''
    task.interaction = {}


def fingerprint(task):
    data = [task.task_id, task.flow_id, task.slots, task.resources, task.payload, task.summary]
    return sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def prepare_confirmation(state, flow):
    task = state.active_task
    if not task.summary:
        task.summary = f'请确认{flow.name}参数：' + '，'.join(
            f'{s.label or s.name}={task.slots[s.name]}'
            for s in flow.slots
            if s.name in task.slots and not s.read_only and s.name != 'output_dir'
        )
    task.confirmed_fingerprint = task.action_request_id = None
    task.summary_fingerprint = fingerprint(task)
    task.summary_turn_id = state.pending_turn.user_message.message_id
    footer = (
        output_summary(task, state.current_session())
        if flow.supports_output_dir
        else CONFIRMATION_GUIDANCE
    )
    return task.summary + '\n' + footer


def authorize(state):
    task = state.active_task
    message = state.pending_turn.user_message
    if (
        task.summary_turn_id
        and task.summary_turn_id != message.message_id
        and explicit_confirmation(message.text) is True
        and task.summary_fingerprint == fingerprint(task)
    ):
        task.confirmed_fingerprint = task.summary_fingerprint
        task.action_request_id = message.message_id
        logger.info('[用户确认] 已核对本轮确认及任务参数，准备提交当前任务。')
        return True
    logger.warning('[任务确认] 原确认已失效，需重新核对参数，本轮未提交任务。')
    return False


def confirmed_payload(state):
    task = state.active_task
    if (
        not task.action_request_id
        or task.action_request_id != state.pending_turn.user_message.message_id
        or task.confirmed_fingerprint != fingerprint(task)
        or task.summary_fingerprint != task.confirmed_fingerprint
    ):
        raise ValueError('请先确认当前任务参数。')
    return task.payload
