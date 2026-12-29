import asyncio
import threading
import time
from unittest.mock import AsyncMock, MagicMock
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from api.v1.endpoints import admin, auth
from utils.config import Settings, settings
from validators import disposable_checker as checker


@pytest.fixture
def app(monkeypatch):
    app = FastAPI()
    app.include_router(admin.router)
    monkeypatch.setattr(settings, "PLATFORM_ADMINS", [
        ("north", " Owner@EXAMPLE.org "), ("west", "other@example.org"), ("north", "member@example.org")])
    monkeypatch.setattr(settings, "DISPOSABLE_REFRESH_COOLDOWN", 3600)
    monkeypatch.setattr(admin, "_next_refresh", 0)
    monkeypatch.setattr(admin, "time", SimpleNamespace(monotonic=lambda: 100))
    sessions = {}
    for token, org, role, email in [
        ("first", "north", "admin", " owner@example.org "),
        ("second", "west", "admin", "other@example.org"),
        ("wrong", "south", "admin", "owner@example.org"),
        ("member", "north", "member", "member@example.org"),
        ("other", "north", "admin", "other@example.org"),
    ]:
        sessions[token] = (dict(organization=org, organization_id=1 if org == "north" else 2,
                                email=email, role=role), time.monotonic() + 300, 'salt')
    monkeypatch.setattr(auth, "sessions", sessions)
    engine = MagicMock()
    db = engine.connect.return_value.__aenter__.return_value
    def lookup(statement, params):
        assert set(statement.compile().params) == set(params) == {"digest", "now"}
        email = next(row[0]["email"] for key, row in sessions.items() if auth.token_digest(key) == params["digest"])
        role = "member" if email == "member@example.org" else "admin"
        return SimpleNamespace(first=lambda: SimpleNamespace(role=role, salt="salt"))
    db.execute = AsyncMock(side_effect=lookup)
    monkeypatch.setattr(auth, "api_engine", engine)
    return app


url = "/admin/disposable-list/refresh"


def headers(token):
    return {"Authorization": "Bearer " + token}


@pytest.mark.asyncio
async def test_permission_and_global_cooldown(app, monkeypatch):
    loop_thread = threading.get_ident()
    calls = []
    started = threading.Event()
    finish = threading.Event()

    def refresh():
        calls.append(threading.get_ident())
        started.set()
        assert finish.wait(3)
        return False

    monkeypatch.setattr(admin, "refresh_disposable_list", refresh)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post(url)).status_code == 401
        for token in ("member", "wrong", "other"):
            assert (await client.post(url, headers=headers(token))).status_code == 403
        assert (await client.get("/admin/disposable-list-health", headers=headers("wrong"))).status_code == 200
        first = asyncio.create_task(client.post(url, headers=headers("first")))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            assert calls[0] != loop_thread
            denied = await client.post(url, headers=headers("second"))
            assert denied.status_code == 429 and denied.headers["Retry-After"] == "3600"
        finally:
            finish.set()
        assert (await first).json()["success"] is False
        assert (await client.post(url, headers=headers("wrong"))).status_code == 403
        assert (await client.post(url, headers=headers("second"))).status_code == 429
        assert len(calls) == 1
        admin.time.monotonic = lambda: 3700
        monkeypatch.setattr(admin, "refresh_disposable_list", lambda: True)
        assert (await client.post(url, headers=headers("second"))).json()["success"] is True
        monkeypatch.setattr(settings, "PLATFORM_ADMINS", [])
        assert (await client.post(url, headers=headers("first"))).status_code == 403


def test_keep_previous_on_failure(monkeypatch):
    monkeypatch.setattr(checker, "_live_domains", {"old.example"})
    monkeypatch.setattr(checker, "_last_fetch_time", time.time())
    monkeypatch.setattr(checker, "_fetch_live_domains", set)
    assert checker.refresh_disposable_list() is False
    assert checker.is_disposable("old.example")
    monkeypatch.setattr(checker, "_fetch_live_domains", lambda: {"fresh.example"})
    assert checker._refresh_if_needed() is False
    monkeypatch.setattr(checker, "_last_fetch_time", 0)
    assert checker._refresh_if_needed() is True
    assert checker.is_disposable("fresh.example")


def test_env(monkeypatch):
    monkeypatch.setenv("PLATFORM_ADMINS", '[["north","owner@example.org"]]')
    monkeypatch.setenv("DISPOSABLE_REFRESH_COOLDOWN", "88")
    cfg = Settings(_env_file=None, DATABASE_URL=settings.DATABASE_URL)
    assert cfg.PLATFORM_ADMINS == [("north", "owner@example.org")]
    assert cfg.DISPOSABLE_REFRESH_COOLDOWN == 88
    with pytest.raises(ValidationError):
        Settings(DISPOSABLE_REFRESH_COOLDOWN=0)
