import asyncio
import json
import uuid
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from backend.infrastructure.logging import logger
from backend.api.schema import ChatResponse, ChatRequest, ChatBotMessage, ChatObject
from backend.domain.messages import UserMessage, MessageType, FocusedObject, ProcessResult
from backend.api.dependencies import get_dialogue_service
from backend.service.dialogue_service import DialogueService
from backend.api.schema import ChatMessageResponse
from backend.api.identity import UserIdentityRequest, validated_owner

router = APIRouter()

class NewSessionRequest(UserIdentityRequest):
    pass

@router.get('/api/sessions')
async def list_sessions(user_id:str=Depends(validated_owner),service:DialogueService=Depends(get_dialogue_service)):
    return await service.list_sessions(user_id)

@router.post('/api/sessions')
async def create_session(request:NewSessionRequest,service:DialogueService=Depends(get_dialogue_service)):
    try:
        return await service.create_session(request.user_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc

@router.delete('/api/sessions/{session_id}')
async def delete_session(session_id:str, user_id:str=Depends(validated_owner),
                         service:DialogueService=Depends(get_dialogue_service)):
    try:
        return await service.delete_session(user_id,session_id)
    except ValueError as exc:
        raise HTTPException(404,str(exc)) from exc


class ChatStream(StreamingResponse):
    """Keep the request-scoped session alive through commit even if the reader leaves."""

    def __init__(self, run):
        self.run = run
        self.frames = asyncio.Queue()
        super().__init__(self.events(), media_type='text/event-stream',
                         headers={'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no'})

    async def produce(self):
        def notify(progress):
            self.frames.put_nowait(('progress', progress))

        try:
            result = await self.run(notify)
            self.frames.put_nowait(('final', result.model_dump(mode='json')))
        except HTTPException as exc:
            self.frames.put_nowait(('error', {'status': exc.status_code, 'detail': exc.detail}))
        except Exception as exc:
            logger.error('[对话流] 处理失败 type={}', type(exc).__name__)
            self.frames.put_nowait(('error', {'status': 500, 'detail': '对话未完成，请使用原消息重试。'}))

    async def events(self):
        yield ': connected\n\n'
        while True:
            try:
                name, data = await asyncio.wait_for(self.frames.get(), timeout=12)
            except TimeoutError:
                yield ': keep-alive\n\n'
                continue
            yield f'event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n'
            if name in ('final', 'error'):
                return

    async def __call__(self, scope, receive, send):
        worker = asyncio.create_task(self.produce())
        try:
            await super().__call__(scope, receive, send)
        finally:
            # A disconnected client can retry the same message_id without resubmitting a write.
            await worker


@router.post('/api/chat', responses={200: {'content': {'text/event-stream': {}}}})
async def chat_endpoint(chat_request: ChatRequest, request: Request,
                        service: DialogueService = Depends(get_dialogue_service)) -> ChatResponse:
    user_message = _build_user_message(chat_request)

    async def run(notify=None):
        try:
            return _build_chat_response(await service.handle_message(user_message, notify=notify))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except (ConnectionError, TimeoutError) as exc:
            raise HTTPException(503, '任务提交暂时失败，请使用相同消息 ID 重试。') from exc

    # API clients may request just the committed result. Both representations run the same graph.
    if 'text/event-stream' in request.headers.get('accept', ''):
        return ChatStream(run)
    return await run()


@router.get("/api/chat/history", response_model=ChatMessageResponse)
async def chat_history_endpoint(user_id: str = Depends(validated_owner),
                                session_id: str | None=Query(default=None,min_length=1,max_length=80),
                                service: DialogueService = Depends(get_dialogue_service)
                                ) -> ChatMessageResponse:
    try:
        chat_history = await service.load_chat_history(user_id,session_id)
    except ValueError as exc:
        raise HTTPException(404,str(exc)) from exc

    return ChatMessageResponse(user_id=user_id, messages=chat_history)




# 将 chat_request（ChatRequest类型）转换为user_message（UserMessage类型）
def _build_user_message(chat_request: ChatRequest) -> UserMessage:
    """
    将请求数据模型转换为领域数据模型 供业务使用
    :param chat_request:
    :return:
    """

    return UserMessage(
        user_id=chat_request.user_id,
        message_id=chat_request.message_id if chat_request.message_id else str(uuid.uuid4()),
        type=MessageType.TEXT if chat_request.text else MessageType.OBJECT,
        text=chat_request.text,
        attachments=[a.model_dump() for a in chat_request.attachments],
        interaction_id=chat_request.interaction_id,
        session_id=chat_request.session_id,
        object=FocusedObject(
            id=chat_request.object.id,
            type=chat_request.object.type,
            title=chat_request.object.title,
            attributes=chat_request.object.attributes,
        ) if chat_request.object else None
    )


# 将 process_result（ProcessResult类型）转换为 chat_response（ChatResponse类型）
def _build_chat_response(process_result: ProcessResult) -> ChatResponse:
    return ChatResponse(
        user_id=process_result.user_id,
        active_interaction_id=process_result.active_interaction_id,
        session_id=process_result.session_id,
        message_id=process_result.message_id,
        messages=[
            ChatBotMessage(
                text=bot_msg.text, progress=bot_msg.progress,
                interaction=bot_msg.interaction, visualization=bot_msg.visualization, chart=bot_msg.chart,
                object=ChatObject(
                    type=bot_msg.object.type,
                    id=bot_msg.object.id,
                    title=bot_msg.object.title,
                    attributes=bot_msg.object.attributes
                ) if bot_msg.object else None
            )
            for bot_msg in process_result.messages
        ]
    )


class JobResumeRequest(UserIdentityRequest):
    session_id: str
    job_id: str


@router.post('/api/chat/resume-job')
async def resume_job(request: JobResumeRequest, service: DialogueService=Depends(get_dialogue_service)):
    try:
        return {'resumed': await service.resume_job(request.user_id,request.session_id,request.job_id)}
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from exc
