"""Upload intake shares chat's owner lock and persisted message replay rules."""
from __future__ import annotations

import asyncio
import hashlib

from backend.domain.messages import FocusedObject, MessageType, ProcessResult, UserMessage
from backend.task.flow.uploads import upload_control
from backend.uploads.parsing import MAX_UPLOAD_BYTES


class UploadParseError(ValueError):
    """Malformed or unsupported bytes; HTTP 422."""


async def handle_upload(service, sender_id: str, task_id: str, message_id: str,
                        data: bytes, filename: str,session_id: str | None=None) -> ProcessResult:
    from backend.service.dialogue_service import _LOCKS

    if not sender_id or not task_id or not message_id:
        raise ValueError("上传需要用户、任务和消息 ID。")
    store = getattr(service.dialogue_engine.job_manager, "upload_store", None)
    if store is None:
        raise ValueError("当前上传服务不可用。")
    if not isinstance(data, bytes) or len(data) > MAX_UPLOAD_BYTES:
        raise UploadParseError("上传文件不能为空，且不得超过 10 MiB。")
    try:
        name = store._name(filename)
    except ValueError as exc:
        raise UploadParseError(str(exc)) from exc
    digest = hashlib.sha256(data).hexdigest()
    index = hashlib.sha256(sender_id.encode("utf-8")).digest()[0] % len(_LOCKS)
    async with _LOCKS[index]:
        state = await service.dialogue_repository.load(sender_id)
        if session_id:
            state.select_session(session_id)
        for session in state.sessions:
            if session_id and session.session_id!=session_id:
                continue
            for turn in session.turns:
                prior = turn.user_message
                if prior.message_id != message_id:
                    continue
                obj = prior.object
                if (prior.type is not MessageType.OBJECT or obj is None or obj.type != "upload"
                        or obj.attributes.get("file_sha256") != digest or obj.attributes.get("name") != name
                        or obj.attributes.get("task_id") != task_id):
                    raise ValueError("message_id 已用于另一条消息，请使用新的消息 ID。")
                return ProcessResult(sender_id, message_id, turn.bot_messages)
        if not data:
            raise UploadParseError("上传文件不能为空，且不得超过 10 MiB。")
        control = upload_control(state)
        if state.sender_id != sender_id or control is None or control["task_id"] != task_id:
            raise ValueError("上传按钮已失效，请使用当前任务消息下的上传按钮。")
        session = state.current_session()
        if session is not None:
            import time
            if time.time() - session.last_activity_at > 60 * 60:
                raise ValueError("会话已过期，请重新发起路网任务。")
        try:
            descriptor = await asyncio.to_thread(store.create, sender_id, data, filename,
                                                  state.active_task.task_id)
        except ValueError as exc:
            raise UploadParseError(str(exc)) from exc
        message = UserMessage(sender_id=sender_id, message_id=message_id, type=MessageType.OBJECT,
            session_id=session_id,
            object=FocusedObject(id=descriptor["id"], type="upload", title=descriptor["name"],
                attributes={"task_id": task_id, "file_sha256": digest, "name": name}))
        result = await service.dialogue_engine.handle_dialogue(state, message)
        await service.dialogue_repository.save(state)
        return result
