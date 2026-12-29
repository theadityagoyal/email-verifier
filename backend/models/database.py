"""Database pools are isolated by event loop.

The ASGI loop owns ApiSession. Background threads run independent event
loops and must never borrow its aiomysql connections. Their async sessions
use NullPool unless a long-lived bulk worker owns the loop.
"""
import asyncio
import logging
import threading
from typing import AsyncGenerator
from urllib.parse import urlparse, urlunparse

from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import sessionmaker

from utils.config import settings
from models.tenant import WorkspaceSession

logger = logging.getLogger(__name__)


def get_async_database_url(database_url=None) -> str:
    """
    Convert synchronous database URL to asynchronous equivalent.

    Handles conversion from mysql+pymysql:// to mysql+aiomysql://
    while preserving all other URL components.
    """
    database_url = database_url or settings.DATABASE_URL
    url = urlparse(database_url)

    # Convert to async driver for MySQL
    if url.scheme == "mysql+pymysql":
        return urlunparse(("mysql+aiomysql",) + url[1:])

    # For other databases or if already async, return as-is
    return database_url


# Even NullPool shares SQLAlchemy's first-connect asyncio mutex across sessions.
# A thread with its own loop needs a separate engine, including on cold startup.
_worker = threading.local()
_bulk_engines = {}
_bulk_lock = threading.Lock()


def bind_bulk_loop(loop):
    """Only persistent executor threads can keep a connection between checks."""
    _worker.bulk_loop = loop


def close_bulk_pools():
    """Called from a synchronous thread after the bulk executor has joined."""
    with _bulk_lock:
        engines = list(_bulk_engines.items())
        _bulk_engines.clear()
    for loop, engine in engines:
        if not loop.is_closed():
            try:
                loop.run_until_complete(engine.dispose())
                loop.run_until_complete(loop.shutdown_default_executor())
            finally:
                loop.close()


def AsyncSessionLocal():
    loop = asyncio.get_running_loop()
    if getattr(_worker, "loop", None) is not loop:
        # Each bulk thread runs one check at a time. Never share its pool
        # with another loop, including a temporary loop on the same thread.
        persistent = getattr(_worker, "bulk_loop", None) is loop
        pool = (dict(pool_size=1, max_overflow=0, pool_pre_ping=True,
                     pool_recycle=settings.DB_POOL_RECYCLE, pool_timeout=settings.DB_POOL_TIMEOUT)
                if persistent else dict(poolclass=NullPool))
        engine = create_async_engine(
            get_async_database_url(),
            **pool,
            connect_args={"connect_timeout": settings.DB_CONNECT_TIMEOUT},
            echo=settings.DEBUG and settings.DEBUG_SQL,
        )
        if persistent:
            with _bulk_lock:
                _bulk_engines[loop] = engine
        _worker.sessions = async_sessionmaker(
            engine, sync_session_class=WorkspaceSession, expire_on_commit=False, autoflush=False)
        _worker.loop = loop
    return _worker.sessions()


# Sync Engine (Alembic / Background Tasks)
# Unaffected by the NullPool fix above — sync DB-API connections have no
# event-loop affinity, so normal pooling here is safe and unchanged.
# pool_pre_ping=True already pings a connection before handing it out, so
# checked-out connections from THIS pool are fine — the crash was never
# about pool checkout, it was about ONE long-held session going idle for
# too long across a whole bulk job (see module docstring FIX note above).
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

# FIX (2026-07-25): expire_on_commit=False — see module docstring FIX note.
# Was previously left at SQLAlchemy's default (True), which is what caused
# implicit re-SELECTs on stale/dead connections after commit() during long
# bulk jobs.
SyncSessionLocal = sessionmaker(
    bind=sync_engine,
    class_=WorkspaceSession,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
)


# Only FastAPI dependencies run on the long-lived ASGI event loop.
api_engine = create_async_engine(
    get_async_database_url(), pool_pre_ping=True, pool_use_lifo=True,
    connect_args={"connect_timeout": settings.DB_CONNECT_TIMEOUT},
    pool_size=settings.DB_POOL_SIZE, max_overflow=settings.DB_MAX_OVERFLOW,
    pool_timeout=settings.DB_POOL_TIMEOUT, pool_recycle=settings.DB_POOL_RECYCLE,
)
ApiSession = async_sessionmaker(api_engine, sync_session_class=WorkspaceSession, expire_on_commit=False, autoflush=False)


# Optional reporting replica. Never use this pool for eligibility or export decisions.
analytics_engine = create_async_engine(
    get_async_database_url(settings.ANALYTICS_DATABASE_URL),
    pool_pre_ping=True, pool_size=settings.REPORT_CONCURRENCY, max_overflow=0,
    pool_timeout=settings.DB_POOL_TIMEOUT, pool_recycle=settings.DB_POOL_RECYCLE,
    connect_args={"connect_timeout": settings.DB_CONNECT_TIMEOUT},
) if settings.ANALYTICS_DATABASE_URL else None
AnalyticsSession = async_sessionmaker(
    analytics_engine, sync_session_class=WorkspaceSession, expire_on_commit=False, autoflush=False,
) if analytics_engine is not None else ApiSession


async def get_analytics_db():
    async with AnalyticsSession() as db:
        yield db


_api_loop = None


def bind_api_loop(loop):
    global _api_loop
    _api_loop = loop


def verification_session():
    if asyncio.get_running_loop() is _api_loop:
        return ApiSession()
    return AsyncSessionLocal()


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    Dependency that provides an async database session for FastAPI endpoints.

    Yields a session and ensures proper cleanup:
    - Commits transaction on success
    - Rolls back on any exception
    - Always closes the session

    Yields:
        AsyncSession: Database session

    Raises:
        SQLAlchemyError: For database-related errors
        Exception: For unexpected errors (after rollback)
    """
    async with ApiSession() as session:
        try:
            yield session
            if session.in_transaction():
                await session.commit()
        except SQLAlchemyError as e:
            await session.rollback()
            logger.error(f"Database error in session: {str(e)}", exc_info=True)
            raise
        except Exception as e:
            await session.rollback()
            logger.error(f"Unexpected error in database session: {str(e)}", exc_info=True)
            raise


async def check_database_connection() -> bool:
    """
    Verify database connectivity on application startup.

    Returns:
        bool: True if connection successful, False otherwise
    """
    try:
        async with api_engine.connect() as session:
            await session.execute(text("SELECT 1"))
        logger.info("Database connection successful")
        return True
    except Exception as e:
        logger.error(f"Database connection failed: {e}")
        return False
