"""Canonical HTTP user_id, with compatibility for existing sender_id clients."""
from fastapi import HTTPException, Query
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator


def resolve_identity(user_id: str | None, sender_id: str | None = None) -> str:
    if user_id is not None and sender_id is not None and user_id.strip() != sender_id.strip():
        raise HTTPException(422, 'user_id 与旧 sender_id 不一致。')
    value = user_id if user_id is not None else sender_id
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(422, '请提供非空 user_id。')
    return value.strip()


def validated_owner(user_id: str | None = Query(default=None, min_length=1, max_length=512),
                    sender_id: str | None = Query(default=None, min_length=1, max_length=512, deprecated=True)) -> str:
    return resolve_identity(user_id, sender_id)


class UserIdentityRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', populate_by_name=True)
    user_id: str = Field(min_length=1, max_length=128, validation_alias=AliasChoices('user_id','sender_id'))

    @model_validator(mode='before')
    @classmethod
    def compatible_identity(cls, data):
        if isinstance(data, dict) and 'user_id' in data and 'sender_id' in data:
            data=dict(data)
            if data['user_id'] != data['sender_id']:
                raise ValueError('user_id 与旧 sender_id 不一致')
            data.pop('sender_id')
        return data

    @field_validator('user_id', mode='before')
    @classmethod
    def trim_identity(cls, value):
        return value.strip() if isinstance(value,str) else value

    @property
    def sender_id(self):
        return self.user_id
