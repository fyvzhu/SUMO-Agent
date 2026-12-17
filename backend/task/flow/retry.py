"""Explicit replies to a failed lookup or a previously confirmed network submission."""
import re
from pathlib import Path

from backend.domain.messages import BotMessage
from backend.infrastructure.logging import logger
from backend.simulation.output_paths import OutputDirectoryError
from backend.task.action.sumo.generate_real_network import submit_generation
from backend.task.command.models import SetSlotsCommand
from .parameters import explicit_confirmation, normalized_parameters, parameter_model


def is_retry(text):
    # Match the entire reply: changing an area, file or directory requires normal confirmation.
    return bool(re.fullmatch(
        r'(?:请|麻烦)?(?:你)?(?:帮我)?(?:再重试|重试|再试|重新下载(?:路网)?|重新尝试)(?:一下|一次)?(?:吧)?',
        (text or '').strip().rstrip('。！!？?'),
    ))


def last_submission(session):
    for turn in reversed(session.turns):
        for message in reversed(turn.bot_messages):
            if message.object and message.object.type == 'job':
                return turn, message.object.id
        # A second retry while still running must not lose the pending job.
        if not is_retry(turn.user_message.text):
            break
    return None, None


async def retry_reply(engine, state):
    if not is_retry(state.pending_turn.user_message.text):
        return None
    task = state.active_task
    if task and task.flow_id == 'real_network_generation':
        if task.step_id == 'collect_place' and task.slots.get('_retry_location'):
            logger.info('[地名重试] 沿用上次未解析成功的地名，重新查询边界，解析后仍需确认。')
            command = SetSlotsCommand(command='set_slots', slots={'location': task.slots['_retry_location']})
            return await engine.task_handler.handle(state, commands=[command])
        if task.interaction.get('kind') == 'confirm':
            return [BotMessage(text='当前路网任务尚未提交，请核对参数后回复“确认”。')]
        return None

    turn, job_id = last_submission(state.current_session())
    if not turn or not engine.job_manager:
        if task or state.current_session().turns:
            return None
        return [BotMessage(text='当前会话没有可直接重试的路网任务，请告诉我需要下载的范围。')]
    previous = turn.user_message
    if not (explicit_confirmation(previous.text) or is_retry(previous.text)):
        return None
    # A suspended consumer may be waiting for the failed network, including
    # after resume-job has already turned the wait into a resource prompt.
    dependency = None
    if task:
        if task.waiting_job.get('job_id') == job_id:
            dependency = task.waiting_job.copy()
        elif (task.interaction.get('kind') == 'resource'
              and task.interaction.get('resource_type') == 'network'
              and any((m.interaction or {}).get('job_id') == job_id for m in turn.bot_messages)):
            dependency = dict(resource_type='network', role=task.interaction['role'])
        else:
            return None
    job = await engine.job_manager.get_job(owner_id=state.user_id, job_id=job_id,
                                           session_id=state.current_session_id)
    if not job or job['request_id'] != previous.message_id or job['session_id'] != state.current_session_id:
        return [BotMessage(text='无法核对原任务，未重新提交。请重新提供路网需求。')]
    parameters = dict(job['parameters'])
    if parameters.pop('session_id', None) != state.current_session_id or parameters.get('network_type') != 'real':
        return None
    if job['status'] != 'FAILED':
        text = {'SUCCESS':'上次路网任务已成功，可在右侧仿真资源栏查看。',
                'CANCELED':'上次路网任务已取消，如需重新生成，请重新提供需求。'}
        return [BotMessage(text=text.get(job['status'], '上次路网任务仍在处理中，请稍等，无需重复提交。'))]

    try:
        # Use only the server-stored payload, including the already resolved
        # place or upload bbox. Reject any change instead of authorizing it.
        parameter_model(parameters).resolved_bbox()
        if normalized_parameters(parameters) != parameters:
            raise ValueError('原任务参数已发生变化')
        directory = parameters.get('output_dir')
        if directory and str(Path(directory).resolve()) != directory:
            raise OutputDirectoryError('原输出位置已变化')
        message = await submit_generation(engine.job_manager, state, parameters, retry=True)
    except ValueError as exc:
        logger.bind(job_id=job_id).warning('[任务重试] 原参数或输出目录无法复用，未提交。原因 {}', exc)
        return [BotMessage(text='原路网参数或输出目录已不可用，未重新提交。请重新指定下载范围和输出位置。')]
    logger.bind(job_id=message.object.id).info('[任务重试] 已按原参数重新提交路网下载，原任务编号 {}。', job_id)
    if dependency:
        task.waiting_job = dict(dependency, job_id=message.object.id)
        task.interaction = {}
        return [message, *await engine.task_handler.handle(state, commands=[])]
    return [message]
