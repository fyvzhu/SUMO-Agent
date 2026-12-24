"""Local single-process SUMO workbench; use one ASGI worker."""
from contextlib import asynccontextmanager
import asyncio
import re
import time
from uuid import uuid4
from fastapi import FastAPI
from sqlalchemy import text
from backend.api.router.chat_router import router as chat_router
from backend.api.router.netedit import router as netedit_router, close_all
from backend.api.router.network_router import router as network_router
from backend.api.router.upload_router import router as upload_router
from backend.api.router.traffic_router import router as traffic_router
from backend.api.dependencies import init_dialogue_engine
from backend.config.config import settings
from backend.infrastructure import database
from backend.infrastructure.sumo.environment import find_netconvert
from backend.infrastructure.sumo.signals.remote import connection_lifespan
from backend.infrastructure.sumo.process_runner import run_process
from backend.skill_runtime.runtime import SkillRuntime
from backend.simulation import NetworkJobManager
from backend.infrastructure.logging import configure_logging, logger

# Configure before ASGI startup so startup failures also reach the file sink.
configure_logging(settings.log_level, settings.log_dir, settings.log_rotation, settings.log_retention,
                  file_level=settings.log_file_level)

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info('[服务启动] 正在初始化 SUMO Agent 及数据库连接')
    database.init_db_engine()
    try:
        await database.create_tables()
        logger.info('[服务启动] 数据库初始化完成，正在加载业务流程及工具')
        runtime = SkillRuntime(
            settings.skill_root, timeout_seconds=settings.skill_timeout_seconds,
            http_timeout_seconds=settings.http_timeout_seconds,
            netconvert_binary=settings.netconvert_binary, sumo_home=settings.sumo_home,
            user_agent=settings.osm_user_agent,
            background_timeout_seconds=settings.background_timeout_seconds,
            real_network_timeout_seconds=settings.real_network_timeout_seconds,
            traffic_cache_root=settings.traffic_cache_root,
            traffic_probe_seconds=settings.traffic_probe_seconds,
            traffic_probe_limit=settings.traffic_probe_limit,
            traffic_calibration_timeout_seconds=settings.traffic_calibration_timeout_seconds,
            traffic_measure_timeout_seconds=settings.traffic_measure_timeout_seconds,
            traffic_max_vehicles=settings.traffic_max_vehicles,
        )
        manager = NetworkJobManager(database.async_session, settings.output_root,
                                    runtime, settings.max_concurrent_jobs)
        from backend.uploads import UploadStore
        manager.upload_store = UploadStore(settings.upload_root)
        init_dialogue_engine(manager)
        async with connection_lifespan():
            try:
                await manager.start()
                app.state.job_manager = manager
                logger.info('[服务启动] SUMO Agent 已就绪，真实路网时限 {} 秒，日志目录 {}',
                            settings.real_network_timeout_seconds, settings.log_dir)
                yield
            finally:
                await manager.close()
    except Exception:
        logger.exception('[服务异常] SUMO Agent 启动或运行期间发生异常')
        raise
    finally:
        await close_all()
        await database.close_db_engine()
        logger.info('[服务关闭] SUMO Agent 已停止')


app = FastAPI(title='SUMO Agent', description='本地单用户交通路网工作台', lifespan=lifespan)
app.include_router(chat_router)
app.include_router(netedit_router)
app.include_router(network_router)
app.include_router(upload_router)
app.include_router(traffic_router)


@app.middleware('http')
async def request_context(request, call_next):
    supplied = request.headers.get('x-request-id', '')
    request_id = supplied if re.fullmatch(r'[A-Za-z0-9_-]{1,128}', supplied) else uuid4().hex
    started = time.monotonic()
    with logger.contextualize(request_id=request_id):
        try:
            response = await call_next(request)
        except Exception:
            logger.exception('[请求失败] {} {} 处理异常', request.method, request.url.path)
            raise
        response.headers['x-request-id'] = request_id
        log = logger.error if response.status_code >= 500 else (
            logger.warning if response.status_code >= 400 else logger.debug)
        log('[请求响应] {} {} 状态码 {}，耗时 {:.3f} 秒',
                    request.method, request.url.path, response.status_code, time.monotonic() - started)
        return response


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
