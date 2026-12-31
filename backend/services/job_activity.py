"""In-flight bulk checks in the local worker pool. Completed rows live in SQL."""
from contextvars import ContextVar
from models.tenant import current_org
from functools import wraps
from threading import Lock
from time import monotonic

_lock = Lock()
_current = ContextVar("bulk_check", default=None)
_running = {}


def track_verification(fn):
    @wraps(fn)
    def wrapped(email, job_id=None, *args, **kwargs):
        if not job_id:
            return fn(email, job_id, *args, **kwargs)
        key = object()
        token = _current.set(key)
        now = monotonic()
        with _lock:
            _running[key] = ((current_org.get(), job_id), email, now, "Preparing", now)
        try:
            return fn(email, job_id, *args, **kwargs)
        finally:
            with _lock:
                del _running[key]
            _current.reset(token)
    return wrapped


def set_stage(stage):
    key = _current.get()
    if key is not None:
        with _lock:
            if key in _running:
                _running[key] = (*_running[key][:3], stage, monotonic())


def running_checks(job_id):
    with _lock:
        rows = [row for row in _running.values() if row[0] == (current_org.get(), job_id)]
    now = monotonic()
    return [
        dict(email=email, stage=stage, elapsed_seconds=int(now-start),
             stage_seconds=int(now-since))
        for _, email, start, stage, since in sorted(rows, key=lambda row: row[2])
    ]


# One coordinator per upload in the supported single-worker deployment.
_coordinators = set()


def coordinating(job_id):
    with _lock:
        return (current_org.get(), job_id) in _coordinators


def coordinate_once(fn):
    @wraps(fn)
    def wrapped(job_id, *args, **kwargs):
        key = (current_org.get(), job_id)
        with _lock:
            if key in _coordinators:
                return
            _coordinators.add(key)
        try:
            return fn(job_id, *args, **kwargs)
        finally:
            with _lock:
                _coordinators.remove(key)
    return wrapped
