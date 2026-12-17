import asyncio
import hashlib
import time
from backend.task.flow.lifecycle import expired
from backend.domain.messages import BotMessage, MessageType, UserMessage, ProcessResult, ChatHistoryMessage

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

    def __init__(self, dialogue_state_repository: DialogueStateRepository, dialogue_engine: DialogueEngine):
        self.dialogue_repository = dialogue_state_repository
        self.dialogue_engine = dialogue_engine

    async def handle_upload(
        self,
        user_id: str,
        task_id: str,
        message_id: str,
        data: bytes,
        filename: str,
        session_id: str | None = None,
        extra_files=(),
    ) -> ProcessResult:
        from backend.service.upload_service import handle_upload

        return await handle_upload(
            self, user_id, task_id, message_id, data, filename, session_id, extra_files
        )

    async def create_session(self, user_id):
        index = hashlib.sha256(user_id.encode('utf-8')).digest()[0] % len(_LOCKS)
        async with _LOCKS[index]:
            state = await self.dialogue_repository.load(user_id)
            session = state.new_session()
            await self.dialogue_repository.save(state)
            logger.bind(session_id=session.session_id).info('[会话创建] 已创建独立会话 {}，使用新的上下文及资源列表。', session.label)
            return self._session_view(session)

    @staticmethod
    def _session_view(session):
        title = session.title
        if title == '新会话' and session.turns:
            title = next((t.user_message.text[:40] for t in session.turns if t.user_message.text), title)
        return {
            'session_id': session.session_id,
            'label': session.label,
            'title': title,
            'started_at': session.started_at,
            'updated_at': session.last_activity_at,
            'message_count': len(session.turns),
        }

    async def list_sessions(self, user_id):
        state = await self.dialogue_repository.load(user_id)
        return {
            'sessions': [self._session_view(s) for s in reversed(state.sessions)],
            'current_session_id': state.current_session_id,
        }

    async def delete_session(self, user_id, session_id):
        index = hashlib.sha256(user_id.encode('utf-8')).digest()[0] % len(_LOCKS)
        async with _LOCKS[index]:
            state = await self.dialogue_repository.load(user_id)
            state.delete_session(session_id)
            state._snapshot_session()
            await self.dialogue_repository.save(state)
            logger.bind(session_id=session_id).info('[会话删除] 已移除会话及对话状态，原有输出文件继续保留。')
            return {
                'deleted_session_id': session_id,
                'current_session_id': state.current_session_id,
                'sessions': [self._session_view(s) for s in reversed(state.sessions)],
            }

    async def handle_message(self, user_message: UserMessage) -> ProcessResult:
        """
        核心处理逻辑(IO：很慢/计算:调用LLM以及执行引擎、比较慢)
        :param user_message:
        :return:
        """

        index = hashlib.sha256(user_message.user_id.encode('utf-8')).digest()[0] % len(_LOCKS)
        async with _LOCKS[index]:
            dialogue_state = await self.dialogue_repository.load(user_message.user_id)
            if user_message.session_id:
                dialogue_state.select_session(user_message.session_id)
            for session in dialogue_state.sessions:
                for turn in session.turns:
                    if (
                        user_message.session_id
                        and session.session_id != user_message.session_id
                        and turn.user_message.session_id != user_message.session_id
                    ):
                        continue
                    if turn.user_message.message_id == user_message.message_id:
                        if turn.user_message.to_dict() != user_message.to_dict():
                            raise ValueError('message_id 已用于另一条消息，请使用新的消息 ID。')
                        dialogue_state.select_session(session.session_id)
                        return ProcessResult(
                            user_message.user_id,
                            user_message.message_id,
                            turn.bot_messages,
                            session.session_id,
                            (
                                dialogue_state.active_task.interaction.get("id")
                                if dialogue_state.active_task
                                else None
                            ),
                        )
            with logger.contextualize(
                session_id=user_message.session_id or dialogue_state.current_session_id or '-'
            ):
                process_result = await self.dialogue_engine.handle_dialogue(dialogue_state, user_message)
            current = dialogue_state.current_session()
            if current and current.title == '新会话' and user_message.text:
                current.title = user_message.text[:40]
            dialogue_state._snapshot_session()
            await self.dialogue_repository.save(dialogue_state)
            return process_result

    async def load_chat_history(
        self, user_id: str, session_id: str | None = None
    ) -> list[ChatHistoryMessage]:
        # 1. 获取用户的所有对话状态信息
        state: DialogueState = await self.dialogue_repository.load(user_id)

        chat_messages: list[ChatHistoryMessage] = []
        for session in state.sessions:
            if session_id and session.session_id != session_id:
                continue
            for turn in session.turns:
                chat_messages.append(
                    HistoryBuilder.render_chat_history_user_message(turn.user_message, session)
                )
                bot_msg = [
                    HistoryBuilder.render_chat_history_bot_message(bot_msg, session)
                    for bot_msg in [*turn.bot_messages, *turn.notifications]
                ]
                chat_messages.extend(bot_msg)

        if session_id and not any(s.session_id == session_id for s in state.sessions):
            raise ValueError('会话不存在，或不属于当前用户。')
        if session_id:
            selected = state.select_session(session_id)
            current = (
                state.active_task.interaction.get('id')
                if state.active_task and not expired(selected, time.time())
                else None
            )
            for item in chat_messages:
                if item.interaction:
                    item.interaction = {**item.interaction, 'active': item.interaction.get('id') == current}
        return chat_messages

    async def resume_job(self, user_id, session_id, job_id):
        """Consume a terminal job exactly once, without creating a user turn or refreshing TTL."""
        from backend.service.resource_service import bind

        index = hashlib.sha256(user_id.encode('utf-8')).digest()[0] % len(_LOCKS)
        async with _LOCKS[index]:
            state = await self.dialogue_repository.load(user_id)
            state.select_session(session_id)
            session, task = state.current_session(), state.active_task
            if not task or task.waiting_job.get('job_id') != job_id or expired(session, time.time()):
                return False
            manager = self.dialogue_engine.job_manager
            job = await manager.get_job(user_id, job_id, session_id=session_id)
            if not job or job['status'] in {'PENDING', 'RUNNING'}:
                return False
            dependency = task.waiting_job
            record = None
            if job['status'] == 'SUCCESS':
                record = await manager.get_network(user_id, job['network_id'], session_id=session_id)
            task.waiting_job = {}
            task.interaction = {}
            if record and record['type'] == dependency['resource_type']:
                bind(self.dialogue_engine, state, record, record['type'], dependency['role'])
                notice = f"所需资源 {record['filename']} 已生成，继续刚才的任务。"
            elif job['status'] == 'FAILED' and job.get('parameters', {}).get('network_type') == 'real':
                notice = '前置路网任务失败。回复“请重试”可按原参数重新下载，也可以提供其他路网。'
            else:
                notice = '前置任务失败或已取消，请重新提供所需资源。'
            # Ephemeral event context for Actions. Persist only the system response.
            state.begin_turn(UserMessage(user_id, 'job:' + job_id, MessageType.OBJECT, session_id=session_id))
            messages = await self.dialogue_engine.task_handler.handle(state, commands=[])
            state.pending_turn = None
            session.turns[-1].notifications.extend([BotMessage(text=notice), *messages])
            state._snapshot_session()
            await self.dialogue_repository.save(state)
            logger.bind(session_id=session_id,job_id=job_id).info('[任务衔接] 已处理前置任务结果，执行状态 {}。', job['status'])
            return True
