import uuid
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel,Field,field_validator
from backend.api.schema import ChatResponse, ChatRequest, ChatBotMessage, ChatObject
from backend.domain.messages import UserMessage, MessageType, FocusedObject, ProcessResult, ChatHistoryMessage
from backend.api.dependencies import get_dialogue_service
from backend.service.dialogue_service import DialogueService
from backend.api.schema import ChatMessageResponse
from backend.task.flow.uploads import upload_for_history

router = APIRouter()

class NewSessionRequest(BaseModel):
    sender_id:str=Field(min_length=1,max_length=128)
    @field_validator('sender_id')
    @classmethod
    def nonempty_owner(cls,value):
        if not value.strip():raise ValueError('用户标识不能为空')
        return value.strip()

@router.get('/api/sessions')
async def list_sessions(sender_id:str=Query(min_length=1,max_length=128),service:DialogueService=Depends(get_dialogue_service)):
    return await service.list_sessions(sender_id)

@router.post('/api/sessions')
async def create_session(request:NewSessionRequest,service:DialogueService=Depends(get_dialogue_service)):
    return await service.create_session(request.sender_id)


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
async def chat_history_endpoint(sender_id: str = Query(min_length=1, max_length=128),
                                session_id: str | None=Query(default=None,min_length=1,max_length=80),
                                service: DialogueService = Depends(get_dialogue_service)
                                ) -> ChatMessageResponse:
    try:
        chat_history = await service.load_chat_history(sender_id,session_id)
    except ValueError as exc:
        raise HTTPException(404,str(exc)) from exc

    return ChatMessageResponse(sender_id=sender_id, messages=chat_history)




# 将 chat_request（ChatRequest类型）转换为user_message（UserMessage类型）
def _build_user_message(chat_request: ChatRequest) -> UserMessage:
    """
    将请求数据模型转换为领域数据模型 供业务使用
    :param chat_request:
    :return:
    """

    return UserMessage(
        sender_id=chat_request.sender_id,
        message_id=chat_request.message_id if chat_request.message_id else str(uuid.uuid4()),
        type=MessageType.TEXT if chat_request.text else MessageType.OBJECT,
        text=chat_request.text,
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
        sender_id=process_result.sender_id,
        message_id=process_result.message_id,
        messages=[
            ChatBotMessage(
                text=bot_msg.text,
                upload=upload_for_history(bot_msg.upload),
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
