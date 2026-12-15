"""The HTTP and application identity contract is user_id only."""
from typing import Annotated

from fastapi import HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator


def normalize_user_id(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 128:
        raise ValueError('请提供非空且不超过128字符的 user_id。')
    return value.strip()


def validated_owner(user_id: Annotated[str, Query(min_length=1, max_length=128)]) -> str:
    try:
        return normalize_user_id(user_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


class UserIdentityRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    user_id: str = Field(min_length=1, max_length=128)

    @field_validator('user_id', mode='before')
    @classmethod
    def trim_identity(cls, value):
        return normalize_user_id(value)
