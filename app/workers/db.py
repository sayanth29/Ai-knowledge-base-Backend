from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import(
    async_session,
    async_sessionmaker,
    create_async_engine
)
from sqlalchemy.pool import NullPool

from app.core.config import settings


# ---------------------------------------------------------------------------
# Database configuration for Celery workers
# ---------------------------------------------------------------------------

database_url= make_url(settings.DATABASE_URL
)

if database_url.drivername == "postgresql":
    database_url = database_url.set(
        drivername="postgresql+asyncpg"
    )

elif database_url.drivername != "postgresql+asyncpg":
    raise ValueError("Worker requires a PostgreSQL asyncpg database URL.")


worker_engine = create_async_engine(
    database_url,
    poolclass=NullPool,
    pool_pre_ping=True,
)


WorkerSession = async_sessionmaker(
    bind=worker_engine,
    class_=async_session,
    expire_on_commit=False,
)

async def close_worker_db() -> None:
    await worker_engine.dispose()