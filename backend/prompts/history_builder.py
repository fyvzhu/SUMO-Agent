from backend.domain.state import Session
from backend.domain.messages import UserMessage, BotMessage, ChatHistoryMessage


class HistoryBuilder:
    @staticmethod
    def render_chat_history_user_message(user_message: UserMessage, session: Session):

        return ChatHistoryMessage(
            session_id=session.session_id,
            role="user",
            text=user_message.text,
            attachments=[dict(ref, name=session.attachments.get(ref['resource_id'], {}).get('name'))
                         for ref in user_message.attachments],
            object=user_message.object
        )

    @staticmethod
    def render_chat_history_bot_message(bot_message: BotMessage, session: Session):
        return ChatHistoryMessage(
            session_id=session.session_id,
            role="bot",
            text=bot_message.text, progress=bot_message.progress,
            object=bot_message.object,
            interaction=bot_message.interaction, visualization=bot_message.visualization, chart=bot_message.chart,
        )
