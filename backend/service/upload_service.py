"""Upload intake shares chat's owner lock and persisted message replay rules."""

from __future__ import annotations

import asyncio
import hashlib
import time

from backend.domain.messages import BotMessage, FocusedObject, MessageType, ProcessResult, UserMessage
from backend.task.flow.uploads import upload_control
from backend.task.flow.lifecycle import SESSION_IDLE_MONTHS, expired
from backend.uploads.parsing import upload_limit
from backend.infrastructure.logging import logger
from backend.skill_runtime.operation_labels import field_name


class UploadParseError(ValueError):
    """Malformed or unsupported bytes; HTTP 422."""


async def handle_upload(
    service,
    user_id: str,
    task_id: str,
    message_id: str,
    data: bytes,
    filename: str,
    session_id: str | None = None,
    extra_files=(),
) -> ProcessResult:
    from backend.service.dialogue_service import _LOCKS

    if not user_id or not task_id or not message_id:
        raise ValueError("上传需要用户、任务和消息 ID。")
    store = getattr(service.dialogue_engine.job_manager, "upload_store", None)
    if store is None:
        raise ValueError("当前上传服务不可用。")
    if not isinstance(data, bytes) or len(data) > upload_limit(filename):
        raise UploadParseError("上传文件为空或超过该类型的大小限制。")
    try:
        name = store._name(filename)
    except ValueError as exc:
        raise UploadParseError(str(exc)) from exc
    digest = hashlib.sha256(data).hexdigest()
    if extra_files:
        import json

        parts = [(data, name), *((body, store._name(title)) for body, title in extra_files)]
        digest = hashlib.sha256(
            json.dumps([(title, hashlib.sha256(body).hexdigest()) for body, title in parts]).encode()
        ).hexdigest()
    index = hashlib.sha256(user_id.encode("utf-8")).digest()[0] % len(_LOCKS)
    async with _LOCKS[index]:
        state = await service.dialogue_repository.load(user_id)
        if session_id:
            state.select_session(session_id)
        for session in state.sessions:
            for turn in session.turns:
                prior = turn.user_message
                if session_id and session.session_id != session_id and prior.session_id != session_id:
                    continue
                if prior.message_id != message_id:
                    continue
                obj = prior.object
                if (
                    prior.type is not MessageType.OBJECT
                    or obj is None
                    or obj.type != "upload"
                    or obj.attributes.get("file_sha256") != digest
                    or obj.attributes.get("name") != name
                    or obj.attributes.get("task_id") != task_id
                ):
                    raise ValueError("message_id 已用于另一条消息，请使用新的消息 ID。")
                state.select_session(session.session_id)
                return ProcessResult(
                    user_id,
                    message_id,
                    turn.bot_messages,
                    session.session_id,
                    state.active_task.interaction.get("id") if state.active_task else None,
                )
        if not data and not extra_files:
            raise UploadParseError("上传文件为空或超过该类型的大小限制。")
        session = state.current_session()
        received_at = time.time()
        if session is not None:
            if expired(session, received_at):
                service.dialogue_engine._prepare_session(state)
                message = UserMessage(
                    user_id,
                    message_id,
                    MessageType.OBJECT,
                    session_id=session_id,
                    object=FocusedObject(
                        id='expired-upload',
                        type='upload',
                        title=name,
                        attributes={'task_id': task_id, 'file_sha256': digest, 'name': name},
                    ),
                )
                state.begin_turn(message)
                messages = [
                    BotMessage(
                        text=f'会话已超过{SESSION_IDLE_MONTHS}个月未活动，已开启新会话。请重新提供路网需求；本次未接收文件。'
                    )
                ]
                state.pending_turn.bot_messages.extend(messages)
                state.commit_turn()
                state._snapshot_session()
                logger.bind(session_id=state.current_session_id).info('[文件上传] 原会话已超时，本次未接收上传文件，已新建会话。')
                await service.dialogue_repository.save(state)
                return ProcessResult(user_id, message_id, messages, state.current_session_id)
        control = upload_control(state)
        if state.user_id != user_id or control is None or control["task_id"] != task_id:
            raise ValueError("上传按钮已失效，请使用当前任务消息下的上传按钮。")
        # Accept activity at intake, before parsing/fsync can cross the idle boundary.
        # Failed parsing does not save this state; a retry keeps the original deadline.
        if session is not None:
            session.last_activity_at = received_at
        log = logger.bind(session_id=state.current_session_id)
        log.info('[文件上传] 已核验当前上传入口，正在检查文件格式、内容及用途 {}。', field_name(control['role']))
        try:
            if extra_files and not control.get('multiple'):
                raise ValueError('当前步骤只需要一个文件。')
            parts = parts if extra_files else [(data,name)]
            rejected = {}
            records = await register_files(
                service.dialogue_engine.job_manager, state, control, parts, rejected=rejected
            )
            descriptor = records[0]
            log.info('[文件上传] 文件解析及登记完成，共接收 {} 个文件，继续当前任务。', len(records))
        except ValueError as exc:
            log.warning('[文件上传] {} 文件未通过校验，原因 {}', field_name(control['role']), exc)
            raise UploadParseError(str(exc)) from exc
        message = UserMessage(
            user_id=user_id,
            message_id=message_id,
            type=MessageType.OBJECT,
            session_id=session_id,
            object=FocusedObject(
                id=descriptor["id"],
                type="upload",
                title=descriptor["name"],
                attributes={"task_id": task_id, "file_sha256": digest, "name": name},
            ),
        )
        if extra_files:
            message.object.attributes['input_ids'] = [r['id'] for r in records[1:]]
            message.object.title = '、'.join(r['name'] for r in records)
        if rejected:
            message.object.attributes['rejected'] = rejected
        result = await service.dialogue_engine.handle_dialogue(state, message)
        state._snapshot_session()
        await service.dialogue_repository.save(state)
        return result


async def register_files(manager, state, control, parts, *, origin=None, rejected=None):
    """One validation and import path for browser files and authorized local files."""
    owner, sid, task = state.user_id, state.current_session_id, state.active_task
    store = manager.upload_store
    kind = control['resource_type']
    data, name = parts[0]
    if kind == 'network':
        kwargs = {'origin':origin} if origin else {}
        return [await manager.import_network(owner, sid, data, name, **kwargs)]
    if kind == 'demand_pair':
        networks = [(data, name) for data, name in parts if name.lower().endswith('.net.xml')]
        demands = [(data, name) for data, name in parts if name.lower().endswith('.rou.xml')]
        if len(networks) + len(demands) != len(parts) or len(networks) > 1 or len(demands) > 1:
            raise ValueError('请提供一份 .net.xml 路网和一份 .rou.xml 车流，也可分别提供。')
        records = []
        for role, group in (('source_network', networks), ('source_demand', demands)):
            if not group:
                continue
            try:
                if role == 'source_network':
                    records.extend(await register_files(
                        manager, state, {'resource_type': 'network'}, group, origin=origin
                    ))
                else:
                    records.append(await asyncio.to_thread(
                        store.create_input, owner, sid, task.task_id, role, *group[0], origin=origin
                    ))
            except ValueError as exc:
                if rejected is None or len(parts) == 1:
                    raise
                rejected[role] = str(exc)
                logger.warning('[文件上传] {}未通过校验，原因 {}', field_name(role), exc)
        if not records:
            raise ValueError(' '.join(rejected.values()))
        return records
    if kind == 'demand_input':
        from backend.uploads.traffic_inputs import partition_inputs
        accepted, errors = await asyncio.to_thread(partition_inputs, parts, control['roles'], control['role'])
        if errors:
            reason = '未接收以下文件：' + '、'.join(errors)
            if not accepted or rejected is None:
                raise ValueError(reason)
            rejected[kind] = reason
            logger.warning('[文件校验] 已保留可识别的 {} 份车流输入，{}', len(accepted), reason)
        return [await asyncio.to_thread(store.create_input, owner, sid, task.task_id, role, body, title)
                for role, (body, title) in accepted.items()]
    return [await asyncio.to_thread(store.create, owner, data, name, task.task_id, session_id=sid)]
