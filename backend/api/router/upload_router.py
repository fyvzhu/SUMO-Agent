"""Bounded multipart network input endpoint."""
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from backend.api.dependencies import get_dialogue_service
from backend.api.router.chat_router import _build_chat_response
from backend.api.schema import ChatResponse
from backend.service.dialogue_service import DialogueService
from backend.service.upload_service import UploadParseError
from backend.uploads.parsing import upload_limit
from backend.api.identity import normalize_user_id

router = APIRouter()


@router.post("/api/uploads", response_model=ChatResponse)
async def upload_endpoint(
    task_id: Annotated[str, Form(min_length=1, max_length=128)],
    message_id: Annotated[str, Form(min_length=1, max_length=128)],
    file: Annotated[list[UploadFile], File()],
    user_id: Annotated[str, Form(min_length=1, max_length=128)],
    service: DialogueService = Depends(get_dialogue_service),
    session_id: Annotated[str | None,Form(max_length=80)]=None,
) -> ChatResponse:
    try:
        try:
            owner = normalize_user_id(user_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if not 1 <= len(file) <= 4:
            raise UploadParseError('请一次上传 1 至 4 个文件。')
        parts = []
        for item in file:
            limit = upload_limit(item.filename)
            data = bytearray()
            while chunk := await item.read(min(64*1024,limit+1-len(data))):
                data.extend(chunk)
                if len(data)>limit or sum(len(body) for body,_ in parts)+len(data)>64*1024*1024:
                    raise UploadParseError(f'文件超出限制（单文件 {limit//1048576} MiB，合计 64 MiB）。')
            parts.append((bytes(data),item.filename or ''))
        kwargs = {'extra_files':parts[1:]} if len(parts)>1 else {}
        result = await service.handle_upload(owner,task_id,message_id,*parts[0],session_id,**kwargs)
        return _build_chat_response(result)
    except UploadParseError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ConnectionError, TimeoutError) as exc:
        raise HTTPException(503, "上传服务暂时不可用，请使用相同消息 ID 重试。") from exc
    finally:
        for item in file:
            await item.close()
