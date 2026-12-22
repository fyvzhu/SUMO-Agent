import time

from backend.agent.runtime import Agent
from backend.domain.state import DialogueState
from backend.domain.lifecycle import prepare_session
from backend.domain.messages import UserMessage, ProcessResult, MessageType
from backend.infrastructure.logging import logger
from backend.uploads.analysis import intake


class DialogueEngine:
    def __init__(self, job_manager=None, *, llm=None):
        self.agent = Agent(llm)
        self.job_manager = job_manager

    async def handle_dialogue(self, state: DialogueState,
                              user_message: UserMessage, *, notify=None) -> ProcessResult:
        if user_message.user_id != state.user_id:
            raise ValueError('Message sender does not own this dialogue')
        if user_message.session_id:
            state.select_session(user_message.session_id)
        for session in state.sessions:
            for turn in session.turns:
                if (user_message.session_id and session.session_id!=user_message.session_id
                        and turn.user_message.session_id!=user_message.session_id):
                    continue
                if turn.user_message.message_id == user_message.message_id:
                    return ProcessResult(user_id=state.user_id, message_id=user_message.message_id,
                                         messages=turn.bot_messages,session_id=session.session_id)
        prepare_session(state, time.time())
        if user_message.attachments and state.current_session_id != user_message.session_id:
            raise ValueError('附件所属会话已过期，请在新会话重新添加')

        if user_message.interaction_id and (not state.active_task or
                state.active_task.interaction.get('id') != user_message.interaction_id):
            raise ValueError('当前操作已失效，请使用最新任务消息。')

        state.begin_turn(user_message)
        logger.bind(session_id=state.current_session_id).info(
            '[请求处理] 已接收{}消息，会话 {} 第 {} 轮，正在核对任务上下文。',
            '文本' if user_message.type is MessageType.TEXT else '资源',
            state.current_session().label, len(state.current_session().turns)+1)

        with intake():
            msgs = [await self.agent.run(self, state, notify=notify)]

        state.pending_turn.bot_messages.extend(msgs)

        state.commit_turn()
        logger.debug('Dialogue turn committed session_id={} turn_id={} messages={}',
            state.current_session_id,state.current_session().turns[-1].turn_id,len(msgs))

        return ProcessResult(
            user_id=user_message.user_id,
            message_id=user_message.message_id,
            messages=msgs,
            active_interaction_id=state.active_task.interaction.get("id") if state.active_task else None,
            session_id=state.current_session_id
        )
