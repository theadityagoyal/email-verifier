"""Global ThreadPoolExecutor for blocking I/O operations (SMTP validation)."""
import asyncio
import threading
import logging
from collections import OrderedDict, deque
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import copy_context
from typing import Optional

from utils.config import settings

logger = logging.getLogger(__name__)

# Global executor - configurable via settings
_executor: Optional["BulkExecutor"] = None


THREAD_LOOP_IO_WORKERS = 4
_thread_local = threading.local()


class BulkExecutor(ThreadPoolExecutor):
    """Give each workspace a turn, even when one has many simultaneous uploads."""

    def __init__(self, max_workers, **kwargs):
        super().__init__(max_workers, **kwargs)
        self._turns = OrderedDict()
        self._turn_lock = threading.Lock()

    def submit_check(self, fn, *args, **kwargs):
        from models.tenant import organization_id
        org = organization_id()
        future = Future()
        with self._turn_lock:
            queue = self._turns.setdefault(org, deque())
            queue.append((future, copy_context(), fn, args, kwargs))
            try:
                # Each accepted item schedules exactly one dispatch. This also
                # lets normal shutdown drain work without submitting from callbacks.
                super().submit(self._next_check)
            except BaseException:
                queue.pop()
                if not queue:
                    del self._turns[org]
                raise
        return future

    def _next_check(self):
        with self._turn_lock:
            org, queue = self._turns.popitem(last=False)
            future, context, fn, args, kwargs = queue.popleft()
            if queue:
                self._turns[org] = queue
        if future.set_running_or_notify_cancel():
            try:
                future.set_result(context.run(fn, *args, **kwargs))
            except BaseException as exc:
                future.set_exception(exc)


def worker_loop() -> asyncio.AbstractEventLoop:
    loop = getattr(_thread_local, "loop", None)
    if loop is None or loop.is_closed():
        loop = asyncio.new_event_loop()
        # Bound this loop's own to_thread()/run_in_executor() pool instead
        # of letting asyncio lazily create its default-sized one (up to 32
        # threads) — see THREAD_LOOP_IO_WORKERS comment above.
        loop.set_default_executor(
            ThreadPoolExecutor(
                max_workers=THREAD_LOOP_IO_WORKERS,
                thread_name_prefix=f"bulk-io-{threading.get_ident()}",
            )
        )
        _thread_local.loop = loop
        from models.database import bind_bulk_loop
        bind_bulk_loop(loop)
    return loop


def init_executor(max_workers: Optional[int] = None) -> BulkExecutor:
    """
    Initialize the global ThreadPoolExecutor.

    Args:
        max_workers: Number of worker threads. If None, uses settings.SMTP_MAX_WORKERS

    Returns:
        ThreadPoolExecutor: The initialized executor instance

    Raises:
        ValueError: If max_workers is less than or equal to 0
    """
    global _executor
    if _executor is not None:
        logger.warning("Executor already initialized, returning existing instance")
        return _executor

    workers = settings.SMTP_MAX_WORKERS if max_workers is None else max_workers
    if workers <= 0:
        raise ValueError(f"max_workers must be positive, got {workers}")

    _executor = BulkExecutor(
        max_workers=workers,
        thread_name_prefix="smtp-worker"
    )
    logger.info(f"SMTP executor initialized with {workers} workers")
    return _executor


def get_executor() -> BulkExecutor:
    """
    Get the global ThreadPoolExecutor instance.

    Returns:
        ThreadPoolExecutor: The global executor instance

    Raises:
        RuntimeError: If executor has not been initialized
    """
    if _executor is None:
        raise RuntimeError("Executor not initialized. Call init_executor() first.")
    return _executor


def shutdown_executor(wait: bool = True) -> None:
    """
    Shutdown the global executor gracefully.

    Args:
        wait: If True, wait for all submitted tasks to complete before shutdown
    """
    global _executor
    if _executor is not None:
        logger.info(f"Shutting down SMTP executor (wait={wait}, active_threads={_executor._thread_name_prefix})")
        _executor.shutdown(wait=wait)
        if wait:
            from models.database import close_bulk_pools
            close_bulk_pools()
        _executor = None
        logger.info("SMTP executor shutdown complete")
    else:
        logger.warning("Attempted to shutdown executor that was not initialized")
