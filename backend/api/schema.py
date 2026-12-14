"""HTTP contracts for the local, single-user SUMO workbench."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from backend.domain.messages import ChatHistoryMessage


class ChatObject(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['network', 'job']
    id: str = Field(min_length=1, max_length=128)
    title: str | None = Field(default=None, max_length=300)
    attributes: dict = Field(default_factory=dict)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    sender_id: str = Field(min_length=1, max_length=128)
    message_id: str | None = Field(default=None, min_length=1, max_length=128)
    text: str | None = Field(default=None, max_length=8000)
    object: ChatObject | None = None
    session_id: str | None = Field(default=None,min_length=1,max_length=80,pattern=r'^[A-Za-z0-9_-]+$')

    @field_validator('sender_id', 'text', mode='before')
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode='after')
    def one_message(self):
        if bool(self.text) == (self.object is not None):
            raise ValueError('必须且只能提供一条非空 text 或 object 消息')
        return self


class ChatBotMessage(BaseModel):
    text: str | None = None
    object: ChatObject | None = None
    upload: dict | None = None


class ChatResponse(BaseModel):
    sender_id: str
    message_id: str
    messages: list[ChatBotMessage]


class ChatMessageResponse(BaseModel):
    sender_id: str
    messages: list[ChatHistoryMessage]
