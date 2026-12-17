import uuid
from fastapi import APIRouter, Depends, HTTPException, Query
from backend.api.schema import ChatResponse, ChatRequest, ChatBotMessage, ChatObject
from backend.domain.messages import UserMessage, MessageType, FocusedObject, ProcessResult
from backend.api.dependencies import get_dialogue_service
from backend.service.dialogue_service import DialogueService
from backend.api.schema import ChatMessageResponse
from backend.task.flow.uploads import upload_for_history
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


# 1. 定义路由接口


@router.post("/api/chat")
async def chat_endpoint(
        chat_request: ChatRequest,
        service: DialogueService = Depends(get_dialogue_service)
) -> ChatResponse:
    # 1. 处理输入接口模型
    user_message = _build_user_message(chat_request)

    try:
        process_result: ProcessResult = await service.handle_message(user_message)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ConnectionError, TimeoutError) as exc:
        raise HTTPException(503, '任务提交暂时失败，请使用相同消息 ID 重试。') from exc


    # 3. 处理输出接口模型
    return _build_chat_response(process_result)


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
                text=bot_msg.text,
                upload=upload_for_history(bot_msg.upload),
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
