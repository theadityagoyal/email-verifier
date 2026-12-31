"""The organization is resolved by authentication, never by dashboard input."""
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import BigInteger, Column, event, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, with_loader_criteria

current_org = ContextVar("organization_id", default=None)


def organization_id():
    value = current_org.get()
    if value is None:
        raise RuntimeError("Organization context required")
    return value


@contextmanager
def organization_scope(value):
    token = current_org.set(value)
    try:
        yield
    finally:
        current_org.reset(token)


class Owned:
    organization_id = Column(BigInteger, nullable=False, index=True)


class WorkspaceSession(Session):
    """Never reuse a session's identity map across organizations."""


def _bind(session):
    org = organization_id()
    if session.info.setdefault("organization_id", org) != org:
        raise RuntimeError("Organization changed during session")
    return org


@event.listens_for(WorkspaceSession, "do_orm_execute")
def scope_statement(state):
    org = _bind(state.session)
    if state.is_select or state.is_update or state.is_delete:
        state.statement = state.statement.options(with_loader_criteria(
            Owned, lambda row: row.organization_id == org, include_aliases=True
        ))


@event.listens_for(WorkspaceSession, "before_flush")
def scope_writes(session, *_):
    org = _bind(session)
    for row in session.new | session.dirty | session.deleted:
        if isinstance(row, Owned):
            if row in session.new and row.organization_id is None:
                row.organization_id = org
            if row.organization_id != org:
                raise RuntimeError("Cross-organization write rejected")


def organization_ids():
    from models.sync_pool import sync_engine
    from models.identity import organizations
    # Retry only directory discovery, before any worker can claim a job.
    for attempt in range(2):
        try:
            with sync_engine.connect() as connection:
                return list(connection.scalars(select(organizations.c.id)))
        except DBAPIError as exc:
            if attempt or not exc.connection_invalidated:
                raise
