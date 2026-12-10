"""Local single-process SUMO workbench; use one ASGI worker."""
from contextlib import asynccontextmanager
import asyncio
from fastapi import FastAPI
from sqlalchemy import text
from backend.api.router.chat_router import router as chat_router
from backend.api.router.network_router import router as network_router
from backend.api.dependencies import init_dialogue_engine
from backend.config.config import settings
from backend.infrastructure import database
from backend.infrastructure.sumo.environment import find_netconvert
from backend.infrastructure.sumo.process_runner import run_process
from backend.skill_runtime.runtime import SkillRuntime
from backend.simulation import NetworkJobManager


@asynccontextmanager
async def lifespan(app: FastAPI):
    database.init_db_engine()
    manager = None
    try:
        await database.create_tables()
        runtime = SkillRuntime(
            settings.skill_root, timeout_seconds=settings.skill_timeout_seconds,
            http_timeout_seconds=settings.http_timeout_seconds,
            netconvert_binary=settings.netconvert_binary, sumo_home=settings.sumo_home,
            user_agent=settings.osm_user_agent,
        )
        manager = NetworkJobManager(database.async_session, settings.output_root,
                                    runtime, settings.max_concurrent_jobs, legacy_workspace_root=settings.workspace_root)
        init_dialogue_engine(manager)
        await manager.start()
        app.state.job_manager = manager
        yield
    finally:
        if manager is not None:
            await manager.close()
        await database.close_db_engine()


app = FastAPI(title='SUMO Agent', description='本地单用户交通路网工作台', lifespan=lifespan)
app.include_router(chat_router)
app.include_router(network_router)


@app.get('/health')
async def health():
    async with database.async_session() as session:
        await session.execute(text('SELECT 1'))
    try:
        binary = find_netconvert(settings.netconvert_binary, settings.sumo_home)
        await asyncio.wait_for(run_process([str(binary), '--version']), timeout=5)
        netconvert = True
    except (RuntimeError, OSError, TimeoutError):
        netconvert = False
    return {'status': 'ok' if netconvert else 'degraded', 'database': True,
            'netconvert': netconvert, 'llm_configured': bool(settings.llm_model and settings.llm_api_key)}
