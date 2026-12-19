from typing import List, Dict, Any
from backend.domain.state import Turn, Session
from backend.domain.messages import UserMessage, BotMessage, FocusedObject, MessageType, ChatHistoryMessage


class HistoryBuilder:
    """

    将用户消息与机器人回复渲染为 SUMO 对话历史。

    """

    @staticmethod
    def build(turns: List[Turn]) -> str:
        """
        构建历史对话
        :param turns:
        :return:
        """

        msgs: List[str] = []
        for turn in turns:
            # 1. 用户消息
            user_message = turn.user_message
            user_message_str = HistoryBuilder._render_user_message(user_message)
            msgs.append(f"USER: {user_message_str}")
            # 2. 机器人回复消息
            for bot_msg in turn.bot_messages:
                bot_msg_str = HistoryBuilder._render_bot_message(bot_msg)
                msgs.append(f"BOT: {bot_msg_str}")
        return "\n".join(msgs)

    @staticmethod
    def _render_user_message(user_message: UserMessage) -> str:
        """
        渲染用户消息
        :param user_message:
        :return:
        """
        if user_message.type is MessageType.TEXT:
            return HistoryBuilder._render_text_msg(user_message.text)
        else:
            return HistoryBuilder._render_obj_msg(user_message.object)

    @staticmethod
    def _render_text_msg(text: str) -> str:
        return (text or '').strip()

    @classmethod
    def _render_obj_msg(cls, object_msg: FocusedObject) -> str:
        """
        id
        type
        title
        attributes
        :param object_msg:
        :return:
        对象统一输出 label、id、title、attributes。
        """
        if object_msg is None:
            return ''
        label = {'network': '路网对象', 'job': '任务对象', 'upload': '上传文件', 'demand': '车流对象', 'demand_input': '车流输入文件', 'region_input': '路网区域文件'}.get(object_msg.type, '不支持的对象')
        id = object_msg.id
        title = object_msg.title
        attributes: Dict[str, Any] = object_msg.attributes
        attributes_str = " ".join([f"{key}={value}" for key, value in attributes.items()])

        return f"[label={label}, id={id}, title={title}, attributes={attributes_str}]"

    @classmethod
    def _render_bot_message(cls, bot_msg: BotMessage) -> str:
        parts = [HistoryBuilder._render_text_msg(bot_msg.text)]
        if bot_msg.object is not None:
            parts.append(HistoryBuilder._render_obj_msg(bot_msg.object))
        return ' '.join(part for part in parts if part)

    @staticmethod
    def render_chat_history_user_message(user_message: UserMessage, session: Session):

        return ChatHistoryMessage(
            session_id=session.session_id,
            role="user",
            text=user_message.text,
            object=user_message.object
        )

    @staticmethod
    def render_chat_history_bot_message(bot_message: BotMessage, session: Session):
        from backend.task.flow.uploads import upload_for_history
        return ChatHistoryMessage(
            session_id=session.session_id,
            role="bot",
            text=bot_message.text,
            object=bot_message.object,
            upload=upload_for_history(bot_message.upload),
            interaction=bot_message.interaction, visualization=bot_message.visualization, chart=bot_message.chart,
        )
