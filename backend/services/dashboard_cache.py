"""Short-lived, process-local cache for read-only dashboard aggregates."""
import asyncio
from collections import OrderedDict
from functools import wraps
from threading import Lock
from time import monotonic
from weakref import WeakValueDictionary

from sqlalchemy import event
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from models.tenant import current_org
from models.models import Domain, Email, Job, DeliveryFeedback, Notification

from models.operations import Suppression

_TRACKED = (Email, Domain, Job, DeliveryFeedback, Notification, Suppression)
_TABLES = {model.__tablename__ for model in _TRACKED}


_entries = OrderedDict()
_locks = WeakValueDictionary()
_revisions = OrderedDict()
_revision_lock = Lock()


def _revision(org):
    # Unique tokens prevent an evicted generation matching an older cached entry.
    with _revision_lock:
        token = _revisions.setdefault(org, object())
        _revisions.move_to_end(org)
        if len(_revisions) > 128:
            _revisions.popitem(last=False)
        return token


@event.listens_for(Session, "before_flush")
def _track_writes(session, *_):
    for row in session.new | session.dirty | session.deleted:
        if isinstance(row, _TRACKED):
            _mark_change(session, row.__tablename__)


def _mark_change(session, table):
    key = "notifications_changed" if table == "notifications" else "dashboard_changed"
    session.info[key] = True


@event.listens_for(Session, "do_orm_execute")
def _track_bulk(state):
    if state.is_delete or state.is_update or state.is_insert:
        table = getattr(state.statement, "table", None)
        if getattr(table, "name", None) in _TABLES:
            _mark_change(state.session, table.name)


@event.listens_for(Session, "after_commit")
def _invalidate(session):
    for scope in ("dashboard", "notifications"):
        if not session.info.pop(scope + "_changed", False):
            continue
        # Worker threads only change the revision. Cache access stays on the API loop.
        with _revision_lock:
            _revisions.pop((session.info.get("organization_id", current_org.get()), scope), None)


@event.listens_for(Session, "after_rollback")
def _discard_changes(session):
    session.info.pop("dashboard_changed", None)
    session.info.pop("notifications_changed", None)
    session.info.pop("changed_domains", None)


def drop_workspace_reads():
    """On the API loop, release cached rows immediately after deletion."""
    org = current_org.get()
    for key in list(_entries):
        if key[0] == org:
            _entries.pop(key, None)


def cached_read(seconds=30, *, scope="dashboard"):
    def decorate(fn):
        @wraps(fn)
        async def read(*args, **kwargs):
            # FastAPI passes named parameters. Direct calls may supply positional sessions.
            if args or "db" not in kwargs:
                return await fn(*args, **kwargs)
            key = (current_org.get(), fn, tuple(sorted((k, v) for k, v in kwargs.items() if k != "db")))
            lock = _locks.setdefault(key, asyncio.Lock())
            async with lock:
                revision = _revision((key[0], scope))
                hit = _entries.get(key)
                if hit and hit[0] > monotonic() and hit[1] == revision:
                    return hit[2]
                try:
                    value = await fn(**kwargs)
                except DBAPIError as exc:
                    if not exc.connection_invalidated:
                        raise
                    await kwargs["db"].rollback()
                    await asyncio.sleep(0.2)
                    value = await fn(**kwargs)
                if revision != _revision((key[0], scope)):
                    return value
                _entries[key] = (monotonic() + seconds, revision, value)
                _entries.move_to_end(key)
                if len(_entries) > 64:
                    _entries.popitem(last=False)
                return value
        return read
    return decorate
