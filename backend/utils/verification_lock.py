"""Address coalescing across the ASGI and bulk worker event loops."""
import asyncio
import threading
from concurrent.futures import Future
from functools import wraps

from validators.syntax_validator import canonical_email

from models.tenant import current_org


class EmailLockManager:
    """Only hold the thread guard while updating the in-memory registry."""

    def __init__(self):
        self._owners = {}
        self._guard = threading.Lock()

    async def acquire(self, key: str):
        scope = (current_org.get(), key)
        delay = 0.01
        while True:
            with self._guard:
                if scope not in self._owners:
                    token = object()
                    self._owners[scope] = token
                    return token
            # A cancelled waiter owns nothing. Keep executor threads free for
            # DNS and database work needed by the current holder.
            await asyncio.sleep(delay)
            delay = min(0.2, delay * 2)

    async def release(self, key: str, entry):
        scope = (current_org.get(), key)
        with self._guard:
            if self._owners.get(scope) is not entry:
                raise RuntimeError("Verification lock owner mismatch")
            del self._owners[scope]

    def active_lock_count(self):
        with self._guard:
            return len(self._owners)


email_lock_manager = EmailLockManager()


def share_verification(fn):
    """Concurrent requests with the same workspace, upload and freshness share one check."""
    guard = threading.Lock()
    running = {}

    @wraps(fn)
    async def wrapped(email, job_id=None, force_fresh=False):
        if not isinstance(email, str):
            return await fn(email, job_id, force_fresh)
        key = (current_org.get(), job_id, force_fresh, canonical_email(email))
        with guard:
            task = running.get(key)
            owner = task is None
            if owner:
                task = running[key] = Future()
        if not owner:
            result = await asyncio.shield(asyncio.wrap_future(task))
            return result.model_copy(deep=True)
        try:
            result = await fn(email, job_id, force_fresh)
            task.set_result(result)
            return result
        except BaseException as exc:
            task.set_exception(exc)
            raise
        finally:
            with guard:
                running.pop(key, None)

    return wrapped
