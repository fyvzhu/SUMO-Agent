"""HTTP contracts for the local, single-user SUMO workbench."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from backend.domain.messages import ChatHistoryMessage
from backend.api.identity import UserIdentityRequest


class ChatObject(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['network', 'job','demand','demand_input','region_input']
    id: str = Field(min_length=1, max_length=128)
    title: str | None = Field(default=None, max_length=300)
    attributes: dict = Field(default_factory=dict)


class Attachment(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['file', 'network', 'demand', 'region_input', 'demand_input']
    resource_id: str = Field(min_length=1, max_length=128, pattern=r'^[a-zA-Z0-9_-]+$')


class ChatRequest(UserIdentityRequest):
    model_config = ConfigDict(extra='forbid')
    interaction_id: str | None = Field(default=None,min_length=1,max_length=80)
    message_id: str | None = Field(default=None, min_length=1, max_length=128)
    text: str | None = Field(default=None, max_length=8000)
    attachments: list[Attachment] = Field(default_factory=list, max_length=12)
    object: ChatObject | None = None
    session_id: str | None = Field(default=None,min_length=1,max_length=80,pattern=r'^[A-Za-z0-9_-]+$')

    @field_validator('text', mode='before')
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode='after')
    def one_message(self):
        if self.object and self.object.type != 'job':
            raise ValueError('文件与资源统一通过 attachments 提供')
        if self.attachments:
            if not self.session_id or self.object:
                raise ValueError('附件必须随当前会话消息提交')
            if len({(a.type, a.resource_id) for a in self.attachments}) != len(self.attachments):
                raise ValueError('附件重复')
        elif bool(self.text) == (self.object is not None):
            raise ValueError('必须提供消息内容')
        return self


class ChatBotMessage(BaseModel):
    progress: dict | None = None
    text: str | None = None
    object: ChatObject | None = None
    visualization: dict | None = None
    chart: dict | None = None
    interaction: dict | None = None


class ChatResponse(BaseModel):
    active_interaction_id: str | None = None
    user_id: str
    session_id: str | None = None
    message_id: str
    messages: list[ChatBotMessage]


class ChatMessageResponse(BaseModel):
    user_id: str
    messages: list[ChatHistoryMessage]
