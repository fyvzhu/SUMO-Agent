"""Application-scoped components and request-scoped database sessions."""
from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from backend.service.dialogue_service import DialogueService
from backend.repository.dialogue_state_repository import DialogueStateRepository
from backend.engine.dialogue_engine import DialogueEngine
from backend.infrastructure import database
from backend.engine.builder import build_dialogue_engine
from backend.simulation import NetworkJobManager

_dialogue_engine: DialogueEngine | None = None
_job_manager: NetworkJobManager | None = None


def init_dialogue_engine(job_manager):
    global _dialogue_engine, _job_manager
    _job_manager = job_manager
    _dialogue_engine = build_dialogue_engine(job_manager=job_manager)


async def get_engine():
    if _dialogue_engine is None:
        raise HTTPException(503, '对话引擎尚未启动')
    return _dialogue_engine


async def get_job_manager():
    if _job_manager is None:
        raise HTTPException(503, '路网任务管理器尚未启动')
    return _job_manager


async def get_session():
    async with database.async_session() as session:
        yield session


async def get_dialogue_state_repository(session: AsyncSession = Depends(get_session)):
    return DialogueStateRepository(session=session)


async def get_dialogue_service(
    dialogue_state_repository: DialogueStateRepository = Depends(get_dialogue_state_repository),
    dialogue_engine: DialogueEngine = Depends(get_engine),
) -> DialogueService:
    return DialogueService(dialogue_state_repository, dialogue_engine)
