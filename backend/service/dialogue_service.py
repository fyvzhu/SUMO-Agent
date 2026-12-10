import asyncio
import hashlib
from backend.domain.messages import UserMessage, ProcessResult, ChatHistoryMessage

# Bounded local lock pool: serialize each sender without retaining unbounded user IDs.
_LOCKS = [asyncio.Lock() for _ in range(64)]
from backend.repository.dialogue_state_repository import DialogueStateRepository
from backend.engine.dialogue_engine import DialogueEngine
from backend.domain.state import DialogueState
from backend.prompts.history_builder import HistoryBuilder

class DialogueService:
    """
    处理对话的业务类
    """

    def __init__(self, dialogue_state_repository: DialogueStateRepository,
                 dialogue_engine: DialogueEngine):
        self.dialogue_repository = dialogue_state_repository
        self.dialogue_engine = dialogue_engine

    async def handle_message(self, user_message: UserMessage) -> ProcessResult:
        """
        核心处理逻辑(IO：很慢/计算:调用LLM以及执行引擎、比较慢)
        :param user_message:
        :return:
        """

        index = hashlib.sha256(user_message.sender_id.encode('utf-8')).digest()[0] % len(_LOCKS)
        async with _LOCKS[index]:
            dialogue_state = await self.dialogue_repository.load(user_message.sender_id)
            for session in dialogue_state.sessions:
                for turn in session.turns:
                    if turn.user_message.message_id == user_message.message_id:
                        if turn.user_message.to_dict() != user_message.to_dict():
                            raise ValueError('message_id 已用于另一条消息，请使用新的消息 ID。')
                        return ProcessResult(user_message.sender_id, user_message.message_id, turn.bot_messages)
            process_result = await self.dialogue_engine.handle_dialogue(dialogue_state, user_message)
            await self.dialogue_repository.save(dialogue_state)
            return process_result

    async def load_chat_history(self, sender_id: str) -> list[ChatHistoryMessage]:
        # 1. 获取用户的所有对话状态信息
        state: DialogueState = await self.dialogue_repository.load(sender_id)

        chat_messages: list[ChatHistoryMessage] = []
        for session in state.sessions:
            for turn in session.turns:
                chat_messages.append(HistoryBuilder.render_chat_history_user_message(turn.user_message, session))
                bot_msg = [HistoryBuilder.render_chat_history_bot_message(bot_msg, session) for bot_msg in
                           turn.bot_messages]
                chat_messages.extend(bot_msg)

        return chat_messages
