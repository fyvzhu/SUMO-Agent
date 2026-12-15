"""Bounded multipart network input endpoint."""
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from backend.api.dependencies import get_dialogue_service
from backend.api.router.chat_router import _build_chat_response
from backend.api.schema import ChatResponse
from backend.service.dialogue_service import DialogueService
from backend.service.upload_service import UploadParseError
from backend.uploads.parsing import MAX_UPLOAD_BYTES
from backend.api.identity import normalize_user_id

router = APIRouter()


@router.post("/api/uploads", response_model=ChatResponse)
async def upload_endpoint(
    task_id: Annotated[str, Form(min_length=1, max_length=128)],
    message_id: Annotated[str, Form(min_length=1, max_length=128)],
    file: Annotated[UploadFile, File()],
    user_id: Annotated[str, Form(min_length=1, max_length=128)],
    service: DialogueService = Depends(get_dialogue_service),
    session_id: Annotated[str | None,Form(max_length=80)]=None,
) -> ChatResponse:
    try:
        try:
            owner = normalize_user_id(user_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        data = bytearray()
        while True:
            chunk = await file.read(min(64 * 1024, MAX_UPLOAD_BYTES + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > MAX_UPLOAD_BYTES:
                raise UploadParseError("上传文件不得超过 10 MiB。")
        result = await service.handle_upload(owner, task_id, message_id, bytes(data), file.filename or "",session_id)
        return _build_chat_response(result)
    except UploadParseError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ConnectionError, TimeoutError) as exc:
        raise HTTPException(503, "上传服务暂时不可用，请使用相同消息 ID 重试。") from exc
    finally:
        await file.close()
