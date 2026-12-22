"""Stage one attachment without submitting a user turn."""
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, Request
from backend.api.dependencies import get_dialogue_service
from backend.api.identity import normalize_user_id
from backend.service.dialogue_service import DialogueService
from backend.uploads.parsing import upload_limit

router = APIRouter()


@router.post("/api/uploads")
async def upload_endpoint(
    request: Request,
    file: Annotated[UploadFile, File()],
    user_id: Annotated[str, Form(min_length=1, max_length=128)],
    session_id: Annotated[str, Form(min_length=1, max_length=80)],
    service: DialogueService = Depends(get_dialogue_service),
):
    try:
        form = await request.form()
        if set(form) != {'file','user_id','session_id'} or len(form.multi_items()) != 3:
            raise ValueError('每次只暂存一个文件，需提供用户和会话')
        owner = normalize_user_id(user_id)
        limit = upload_limit(file.filename)
        data = await file.read(limit + 1)
        if len(data) > limit:
            raise HTTPException(413, '文件超出上传限制')
        return await service.stage_attachment(owner, session_id, data, file.filename or '')
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        await file.close()
