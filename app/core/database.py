from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings


class Base(DeclarativeBase):
    # Shared SQLAlchemy declarative base used by all models and Alembic.
    pass


# Async engine keeps FastAPI request handlers non-blocking.
engine = create_async_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_timeout=settings.db_pool_timeout_seconds,
    pool_recycle=settings.db_pool_recycle_seconds,
)
SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)



async def get_session() -> AsyncGenerator[AsyncSession, None]:
    # Dependency used by API routes to get one database session per request.
    async with SessionLocal() as session:
        yield session
