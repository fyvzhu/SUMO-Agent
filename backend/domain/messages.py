"""

消息类型：两种
UserMessage(用户)
BotMessage(机器人)

to_dict:将实例对象转成字典对象
from_dict:将字典对象转成实例对象

"""
from enum import Enum
from typing import Dict, Any, Literal
from dataclasses import field, dataclass


class MessageType(Enum):
    TEXT = "text"  # 文本类型
    OBJECT = "object"  # 对象类型


@dataclass(slots=True)  # 访问速度比较快/内存占用空间少__dict__
class FocusedObject:
    """
    聚焦对象
    """
    id: str
    type: str
    title: str = ""
    attributes: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "title": self.title,
            "attributes": dict(self.attributes)  # 浅拷贝
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FocusedObject":  # 前向引用 添加一个字符串""作为一个字面量
        return cls(
            id=data['id'],
            type=data['type'],
            title=data.get('title', ''),
            attributes=data.get('attributes', {})
        )


@dataclass(slots=True)
class UserMessage:
    user_id: str  # 用户ID(必填字段)
    message_id: str  # 消息ID(必填字段)
    type: MessageType  # 消息类型（text or object）必填字段
    text: str | None = None  # 文本消息
    object: FocusedObject | None = None  # 对象类型的消息
    session_id: str | None = None
    interaction_id: str | None = None
    attachments: list[dict] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "user_id": self.user_id,
            "message_id": self.message_id,
            "attachments": self.attachments,
            "type": self.type.value,
            "text": self.text,
            "object": self.object.to_dict() if self.object else None,
            **({'interaction_id':self.interaction_id} if self.interaction_id else {}),
            **({'session_id':self.session_id} if self.session_id else {})

        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "UserMessage":
        return cls(
            user_id=data['user_id'],
            message_id=data['message_id'], attachments=data.get('attachments', []),
            type=MessageType(data['type']),
            text=data.get('text'),
            object=FocusedObject.from_dict(data['object']) if data.get('object') else None
            , session_id=data.get('session_id'),interaction_id=data.get('interaction_id')
        )


@dataclass(slots=True)
class BotMessage:
    text: str | None = None  # 主要回复消息的内容
    object: FocusedObject | None = None  # 扩展字段
    visualization: dict | None = None
    chart: dict | None = None
    interaction: dict | None = None
    progress: dict | None = None

    def to_dict(self) -> Dict[str, Any]:
        result = {"text": self.text, "object": self.object.to_dict() if self.object else None}
        if self.progress: result['progress'] = self.progress
        if self.interaction:result['interaction']=self.interaction
        if self.chart is not None:result['chart']=self.chart
        if self.visualization is not None:result['visualization']=dict(self.visualization)
        return result

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BotMessage":
        return cls(
            text=data.get('text'),
            object=FocusedObject.from_dict(data['object']) if data.get('object') else None,
            interaction=data.get('interaction'), progress=data.get('progress'),
            visualization=data.get('visualization'), chart=data.get('chart'),
        )


@dataclass
class ProcessResult:
    user_id: str  # 用户ID
    message_id: str  # 消息ID(内部生成)
    messages: list[BotMessage]  # 回复消息（机器人回复的所有消息都给前端）
    session_id: str | None = None
    active_interaction_id: str | None = None


@dataclass(slots=True)
class ChatHistoryMessage:
    session_id: str
    role: Literal["user", "bot"]
    text: str | None = None
    object: FocusedObject | None = None
    attachments: list[dict] = field(default_factory=list)
    visualization: dict | None = None
    chart: dict | None = None
    interaction: dict | None = None
    progress: dict | None = None
