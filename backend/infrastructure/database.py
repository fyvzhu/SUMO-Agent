"""MySQL lifecycle. Table creation never creates/drops a database or legacy data."""
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from backend.config.config import settings
from backend.persistence.models.base import Base

engine: AsyncEngine | None = None
async_session: async_sessionmaker[AsyncSession]


def init_db_engine():
    global engine, async_session
    if not settings.database_url:
        raise RuntimeError('请先配置 DATABASE_URL，使用独立的 sumo_agent MySQL 数据库。')
    url = make_url(settings.database_url)
    if url.drivername != 'mysql+aiomysql':
        raise RuntimeError('DATABASE_URL 必须使用 mysql+aiomysql 驱动。')
    if url.database in {'commerce', 'customer_service', 'mysql', 'sys', 'performance_schema', 'information_schema'}:
        raise RuntimeError('请为 SUMO Agent 创建独立数据库，不能使用旧业务库或 MySQL 系统库。')
    engine = create_async_engine(url, pool_pre_ping=True, echo=False)
    async_session = async_sessionmaker(engine, expire_on_commit=False)


async def create_tables():
    from backend.persistence.models import dialogue_state_record, job_record, network_record
    from backend.persistence.models.user_record import UserRecord
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


async def close_db_engine():
    if engine is not None:
        await engine.dispose()
