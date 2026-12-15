import asyncio
import hashlib
from backend.domain.messages import UserMessage, ProcessResult, ChatHistoryMessage

# Bounded local lock pool: serialize each sender without retaining unbounded user IDs.
_LOCKS = [asyncio.Lock() for _ in range(64)]
from backend.repository.dialogue_state_repository import DialogueStateRepository
from backend.engine.dialogue_engine import DialogueEngine
from backend.domain.state import DialogueState
from backend.prompts.history_builder import HistoryBuilder
from backend.infrastructure.logging import logger

class DialogueService:
    """
    处理对话的业务类
    """

    def __init__(self, dialogue_state_repository: DialogueStateRepository,
                 dialogue_engine: DialogueEngine):
        self.dialogue_repository = dialogue_state_repository
        self.dialogue_engine = dialogue_engine

    async def handle_upload(self, sender_id: str, task_id: str, message_id: str,
                            data: bytes, filename: str,session_id: str | None=None) -> ProcessResult:
        from backend.service.upload_service import handle_upload
        return await handle_upload(self, sender_id, task_id, message_id, data, filename,session_id)

    async def create_session(self,sender_id):
        index=hashlib.sha256(sender_id.encode('utf-8')).digest()[0]%len(_LOCKS)
        async with _LOCKS[index]:
            state=await self.dialogue_repository.load(sender_id)
            session=state.new_session()
            await self.dialogue_repository.save(state)
            logger.info('Session created user_id={} session_id={}',sender_id,session.session_id)
            return self._session_view(session)

    @staticmethod
    def _session_view(session):
        title=session.title
        if title=='新会话' and session.turns:
            title=next((t.user_message.text[:40] for t in session.turns if t.user_message.text),title)
        return {'session_id':session.session_id,'title':title,'started_at':session.started_at,
            'updated_at':session.last_activity_at,'message_count':len(session.turns)}

    async def list_sessions(self,sender_id):
        state=await self.dialogue_repository.load(sender_id)
        return {'sessions':[self._session_view(s) for s in reversed(state.sessions)],
                'current_session_id':state.current_session_id}

    async def delete_session(self,sender_id,session_id):
        index=hashlib.sha256(sender_id.encode('utf-8')).digest()[0]%len(_LOCKS)
        async with _LOCKS[index]:
            state=await self.dialogue_repository.load(sender_id)
            state.delete_session(session_id)
            state._snapshot_session()
            await self.dialogue_repository.save(state)
            logger.info('Session deleted user_id={} session_id={} selected_session={}',
                sender_id,session_id,state.current_session_id)
            return {'deleted_session_id':session_id,'current_session_id':state.current_session_id,
                'sessions':[self._session_view(s) for s in reversed(state.sessions)]}

    async def handle_message(self, user_message: UserMessage) -> ProcessResult:
        """
        核心处理逻辑(IO：很慢/计算:调用LLM以及执行引擎、比较慢)
        :param user_message:
        :return:
        """

        index = hashlib.sha256(user_message.sender_id.encode('utf-8')).digest()[0] % len(_LOCKS)
        async with _LOCKS[index]:
            dialogue_state = await self.dialogue_repository.load(user_message.sender_id)
            if user_message.session_id:
                dialogue_state.select_session(user_message.session_id)
            for session in dialogue_state.sessions:
                for turn in session.turns:
                    if (user_message.session_id and session.session_id!=user_message.session_id
                            and turn.user_message.session_id!=user_message.session_id):
                        continue
                    if turn.user_message.message_id == user_message.message_id:
                        if turn.user_message.to_dict() != user_message.to_dict():
                            raise ValueError('message_id 已用于另一条消息，请使用新的消息 ID。')
                        return ProcessResult(user_message.sender_id, user_message.message_id, turn.bot_messages,session.session_id)
            with logger.contextualize(session_id=user_message.session_id or dialogue_state.current_session_id or '-'):
                process_result = await self.dialogue_engine.handle_dialogue(dialogue_state, user_message)
            current=dialogue_state.current_session()
            if current and current.title=='新会话' and user_message.text:
                current.title=user_message.text[:40]
            dialogue_state._snapshot_session()
            await self.dialogue_repository.save(dialogue_state)
            return process_result

    async def load_chat_history(self, sender_id: str,session_id: str | None=None) -> list[ChatHistoryMessage]:
        # 1. 获取用户的所有对话状态信息
        state: DialogueState = await self.dialogue_repository.load(sender_id)

        chat_messages: list[ChatHistoryMessage] = []
        for session in state.sessions:
            if session_id and session.session_id!=session_id:
                continue
            for turn in session.turns:
                chat_messages.append(HistoryBuilder.render_chat_history_user_message(turn.user_message, session))
                bot_msg = [HistoryBuilder.render_chat_history_bot_message(bot_msg, session) for bot_msg in
                           turn.bot_messages]
                chat_messages.extend(bot_msg)

        if session_id and not any(s.session_id==session_id for s in state.sessions):
            raise ValueError('会话不存在，或不属于当前用户。')
        return chat_messages
