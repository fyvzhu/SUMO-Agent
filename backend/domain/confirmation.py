"""A confirmation belongs to one task instance, message, payload and resource revision."""

from hashlib import sha256
import json

from backend.infrastructure.logging import logger
from .output_choice import output_gap
from .network_parameters import explicit_confirmation


def invalidate_confirmation(task):
    task.summary_fingerprint = task.summary_turn_id = None
    task.confirmed_fingerprint = task.action_request_id = None
    task.payload = {}
    task.review = {}
    task.interaction = {}


def fingerprint(task):
    data = [task.task_id, task.kind, task.skill, task.output_mode, task.slots, task.resources, task.payload, task.review]
    return sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def prepare_confirmation(state, spec):
    task = state.active_task
    if spec.supports_output_dir and output_gap(task):
        raise ValueError('尚未核实输出位置')
    task.confirmed_fingerprint = task.action_request_id = None
    task.summary_fingerprint = fingerprint(task)
    task.summary_turn_id = state.pending_turn.user_message.message_id
    task.status = 'waiting_approval'


def can_authorize(state):
    task = state.active_task
    message = state.pending_turn.user_message
    session = state.current_session()
    previous = session.turns[-1] if session and session.turns else None
    return bool(
        previous and previous.user_message.message_id == task.summary_turn_id
        and any((m.interaction or {}).get('kind') == 'confirm'
                and m.interaction.get('id') == task.interaction.get('id') for m in previous.bot_messages)
        and task.interaction.get('kind') == 'confirm'
        and task.status == 'waiting_approval'
        and message.object is None and not message.attachments
        and task.summary_turn_id
        and task.summary_turn_id != message.message_id
        and explicit_confirmation(message.text) is True
        and task.summary_fingerprint == fingerprint(task)
    )


def authorize(state):
    if can_authorize(state):
        task = state.active_task
        message = state.pending_turn.user_message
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
