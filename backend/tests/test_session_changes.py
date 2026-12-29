import asyncio
import hashlib
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import BackgroundTasks, HTTPException, Request, Response
from sqlalchemy.exc import OperationalError
from api.v1.endpoints import auth
from utils.rate_limiter import RateLimiter


@pytest.fixture
def account(monkeypatch):
    row = NS(id=7, organization_id=1, slug="north", email="a@example.org",
             name="North", role="admin", salt="00"*16, password_hash="digest")
    monkeypatch.setattr(auth, "sessions", {})
    monkeypatch.setattr(auth, "pending_resets", {})
    monkeypatch.setattr(auth, "limiter", RateLimiter())
    monkeypatch.setattr(auth, "password_hash", lambda *_: "digest")
    monkeypatch.setattr(auth.reset_mail, "configured", lambda: True)
    monkeypatch.setattr(auth, "api_engine", NS(connect=connection(row), begin=connection(row)))
    return row


def connection(row):
    @asynccontextmanager
    async def db():
        yield NS(execute=AsyncMock(return_value=NS(first=lambda: row, rowcount=1)),
                 scalar=AsyncMock(return_value=row.salt))
    return db


request = Request(dict(type="http", headers=[]))
token = "x"*43
digest = hashlib.sha256(token.encode()).digest()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["ok", "revoked", "offline", "other"])
async def test_session_disconnect_retry(account, outcome):
    result = auth.issue(Response(), 1, "north", "North", account.email, "admin", account.salt)
    bearer = NS(credentials=result["token"])
    connections = []

    @asynccontextmanager
    async def connect():
        connections.append(None)
        if len(connections) == 1 or outcome == "offline":
            error = OperationalError(None, None, OSError(), connection_invalidated=outcome != "other")
            yield NS(execute=AsyncMock(side_effect=error))
        else:
            if outcome == "revoked":
                account.role = "member"
            async with connection(account)() as db:
                yield db

    auth.api_engine.connect = connect
    if outcome == "ok":
        assert await auth.require_session(bearer) == result["token"]
    elif outcome == "other":
        with pytest.raises(OperationalError):
            await auth.require_session(bearer)
    else:
        with pytest.raises(HTTPException) as failure:
            await auth.require_session(bearer)
        assert failure.value.status_code == (401 if outcome == "revoked" else 503)
    assert len(connections) == (1 if outcome == "other" else 2)
    assert not auth._pending_checks


@pytest.mark.asyncio
async def test_concurrent_checks_only_share_before_select(account):
    result = auth.issue(Response(), 1, "north", "North", account.email, "admin", account.salt)
    bearer = NS(credentials=result["token"])
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def execute(*args):
        calls.append(account.role)
        snapshot = NS(role=account.role, salt=account.salt)
        if len(calls) == 1:
            started.set()
            await release.wait()
        return NS(first=lambda: snapshot)

    @asynccontextmanager
    async def connect():
        yield NS(execute=execute)

    auth.api_engine.connect = connect
    first = asyncio.gather(*(auth.require_session(bearer) for _ in range(5)), return_exceptions=True)
    await asyncio.wait_for(started.wait(), 2)
    account.role = "member"
    try:
        with pytest.raises(HTTPException) as denied:
            await asyncio.wait_for(auth.require_session(bearer), 2)
        assert denied.value.status_code == 401
    finally:
        release.set()
    assert all(isinstance(e, HTTPException) and e.status_code == 401 for e in await first)
    assert calls == ["admin", "member"]
    assert not auth._pending_checks


@pytest.mark.asyncio
async def test_reset_during_login_cleanup(account):
    started, release = asyncio.Event(), asyncio.Event()

    @asynccontextmanager
    async def last():
        async with connection(account)() as db:
            yield db
        started.set()
        await release.wait()

    auth.api_engine.connect = Mock(side_effect=[connection(account)(), last()])
    auth.pending_resets[digest] = (account, time.monotonic()+900)
    other = auth.issue(Response(), 2, "south", "South", account.email, "admin", "other")
    login = asyncio.create_task(auth.login(auth.Login(organization="north", email=account.email,
                                                       password="old"), request, Response()))
    await asyncio.wait_for(started.wait(), 2)
    assert auth.account_lock(account.id).locked()
    change = asyncio.create_task(auth.reset_password(
        auth.ResetPassword(token=token, password="new-password"), request))
    await asyncio.sleep(0)
    release.set()
    result = await login
    await change
    assert result["token"] not in auth.sessions
    assert other["token"] in auth.sessions


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("role", "member"), ("salt", "changed")])
async def test_revocation(account, field, value):
    result = auth.issue(Response(), 1, "north", "North", account.email, "admin", account.salt)
    assert "salt" not in result
    bearer = NS(credentials=result["token"])
    assert await auth.require_session(bearer) == result["token"]
    setattr(account, field, value)
    with pytest.raises(HTTPException) as error:
        await auth.require_session(bearer)
    assert error.value.status_code == 401
    assert result["token"] not in auth.sessions


@pytest.mark.asyncio
async def test_replacement_requires_acceptance(account, monkeypatch):
    send = Mock(side_effect=[OSError(), None])
    monkeypatch.setattr(auth.reset_mail, "send_reset", send)
    auth.pending_resets[digest] = (account, time.monotonic()+900)
    for failed in (True, False):
        tasks = BackgroundTasks()
        await auth.forgot_password(auth.ForgotPassword(organization="north", email=account.email),
                                   request, tasks)
        assert digest in auth.pending_resets
        await tasks()
        assert (digest in auth.pending_resets) is failed
        assert len(auth.pending_resets) == 1
