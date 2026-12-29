import asyncio
import hashlib
import time
from backend.domain.lifecycle import expired
from backend.domain.messages import UserMessage, ProcessResult, ChatHistoryMessage

# Bounded local lock pool: serialize each sender without retaining unbounded user IDs.
_LOCKS = [asyncio.Lock() for _ in range(64)]
from backend.persistence.repositories.dialogue_state_repository import DialogueStateRepository
from backend.agent.dialogue import DialogueEngine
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

    async def stage_attachment(self, user_id, session_id, data, name):
        from backend.uploads.workspace import stage
        index = hashlib.sha256(user_id.encode('utf-8')).digest()[0] % len(_LOCKS)
        async with _LOCKS[index]:
            state = await self.dialogue_repository.load(user_id)
            state.select_session(session_id)
            session = state.current_session()
            now = time.time()
            if expired(session, now):
                state.expire_session(now)
                await self.dialogue_repository.save(state)
                raise ValueError('会话已过期，请切换至新会话后重新添加附件')
            result = await asyncio.to_thread(stage, self.dialogue_engine.job_manager.upload_store,
                                             user_id, session_id, data, name)
            return result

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
            'sessions': [self._session_view(s) for s in state.recent_sessions()],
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
                'sessions': [self._session_view(s) for s in state.recent_sessions()],
            }

    async def handle_message(self, user_message: UserMessage, *, notify=None) -> ProcessResult:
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
                process_result = await self.dialogue_engine.handle_dialogue(dialogue_state, user_message, notify=notify)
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
                    item.interaction = {**item.interaction, 'active': bool(current and item.interaction.get('id') == current)}
        return chat_messages

    async def resume_job(self, user_id, session_id, job_id):
        """Consume a terminal job exactly once, without creating a user turn or refreshing TTL."""
        from backend.service.resource_service import bind

        index = hashlib.sha256(user_id.encode('utf-8')).digest()[0] % len(_LOCKS)
        async with _LOCKS[index]:
            state = await self.dialogue_repository.load(user_id)
            state.select_session(session_id)
            session = state.current_session()
            source = next((turn for turn in session.turns if any(
                msg.object and msg.object.type == 'job' and msg.object.id == job_id
                for msg in turn.bot_messages)), None)
            if not source or any((msg.interaction or {}).get('job_id') == job_id for msg in source.notifications):
                return False
            engine = self.dialogue_engine
            manager = engine.job_manager
            job = await manager.get_job(user_id, job_id, session_id=session_id)
            if not job or job['status'] not in {'SUCCESS', 'FAILED', 'CANCELED'}:
                return False
            event = {k: job.get(k) for k in ('status', 'progress', 'quality', 'chart')}
            event.update(job_id=job_id, request=source.user_message.text,
                         parameters=job.get('parameters', {}))
            record = None
            if job['status'] == 'SUCCESS':
                record = await manager.get_network(user_id, job['network_id'], session_id=session_id)
                if record:
                    event['result'] = {key: record.get(key) for key in
                                       ('filename','type','nodes','edges','vehicle_count','metadata')}
                    if record.get('type')=='experiment':
                        event['result']['metadata'] = {'experiment':record['metadata']['experiment']}
            elif job['status'] == 'FAILED':
                event['failure'] = job.get('diagnosis')
            from backend.domain.task_context import TaskContext
            from backend.domain.confirmation import invalidate_confirmation
            from backend.skill_runtime.registry import task_spec
            from backend.agent.context_builder import project

            live = not expired(session, time.time())
            if source.submitted:
                submitted = TaskContext.from_dict(source.submitted)
                # The first utterance may have been superseded before confirmation.
                event.update(request={'confirmed_parameters': submitted.slots}, skill=submitted.skill)
                if live and job['status'] == 'FAILED':
                    invalidate_confirmation(submitted)
                    submitted.status = 'failed'
                    state.paused_tasks.append(submitted)
                    event['retry_requires_new_confirmation'] = True
                source.submitted = None
            parent = next((t for t in state.paused_tasks if t.waiting_job.get('job_id') == job_id), None)
            if parent and live:
                expected = parent.waiting_job['resource_type']
                parent.waiting_job = {}
                if job['status'] != 'FAILED':
                    parent.depends_on = None
                roles = [k for k,v in task_spec(parent.kind).resources.items() if v == expected]
                if record and record.get('type') == expected and len(roles) == 1:
                    # Binding uses the parent's scope even if a third task is in the foreground.
                    from dataclasses import replace
                    scoped = replace(state, active_task=parent, focused_object=None)
                    bind(scoped, record, expected, roles[0])
                if not state.active_task and job['status'] == 'SUCCESS' and parent.status != 'deferred':
                    state.resumed_active_task(task_id=parent.task_id)
                    event['resumed'] = project(parent)
                else:
                    if parent.status != 'deferred':
                        parent.status = 'suspended'
                    event['suspended'] = project(parent)
            message = await engine.agent.run(engine, state, terminal=event)
            message.interaction = {**(message.interaction or {'kind':'job_result'}), 'job_id':job_id}
            if job.get('directory') and job['status'] == 'SUCCESS':
                message.interaction['directory'] = job['directory']
            if record and record.get('type') in ('network','demand'):
                message.interaction['produced'] = {record['type']:record['id']}
            if record and record.get('type')=='experiment':
                message.interaction['experiment'] = {**record['metadata']['experiment'],'id':record['id']}
            message.chart = job.get('chart')
            source.notifications.append(message)
            state._snapshot_session()
            await self.dialogue_repository.save(state)
            logger.bind(session_id=session_id, job_id=job_id).info('[Agent] job_event={}', job['status'])
            return True
