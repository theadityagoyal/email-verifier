"""Shared synchronous pool for directory discovery and worker sessions."""
from sqlalchemy import create_engine
from utils.config import settings

sync_engine = create_engine(
    settings.DATABASE_URL,
    connect_args={"connect_timeout": settings.DB_CONNECT_TIMEOUT},
    pool_use_lifo=True,
    pool_pre_ping=True,
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_MAX_OVERFLOW,
    pool_timeout=settings.DB_POOL_TIMEOUT,
    pool_recycle=settings.DB_POOL_RECYCLE,
    echo=settings.DEBUG and settings.DEBUG_SQL,
)
