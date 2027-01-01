from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import Response
from sqlalchemy import create_engine, update

from api.v1.endpoints.dashboard import live_status
from api.v1.endpoints import auth
from models.models import Job, JobStatus, SmtpRetryQueue
from models.tenant import WorkspaceSession, organization_scope
from services import dashboard_cache as cache
from utils.timezone import utc_now_naive


@pytest.mark.asyncio
async def test_only_platform_admin_receives_provider_changes(monkeypatch):
    from validators import smtp_policy
    monkeypatch.setattr(auth, "sessions", {"qa": ({"role": "admin"},)})
    monkeypatch.setattr(auth, "is_platform_admin", lambda _: True)
    signal = dict(provider="Google", blocked=0, rate_limits=1, reason="rate_limited",
                  slowdown=2, remaining_seconds=300)
    monkeypatch.setattr(smtp_policy, "provider_health", lambda: [signal])
    db = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(one=lambda: (False, None))))
    with organization_scope(74):
        status = await live_status(Response(), db, "qa")
        assert status["cooling"] and "keys" in status["versions"]
        signal["remaining_seconds"] = 235
        same = await live_status(Response(), db, "qa")
        assert status["versions"]["health"] == same["versions"]["health"]
        signal["remaining_seconds"] = 0
        ended = await live_status(Response(), db, "qa")
        assert not ended["cooling"] and ended["versions"]["health"] != status["versions"]["health"]


@pytest.mark.asyncio
async def test_live_status_is_scoped_and_keeps_reports_off_the_poll_path():
    engine = create_engine("sqlite://")
    Job.__table__.create(engine)
    SmtpRetryQueue.__table__.create(engine)
    with organization_scope(77), WorkspaceSession(engine) as session:
        session.add(Job(id=1, job_id="one", status=JobStatus.processing))
        session.add(SmtpRetryQueue(id=1, email="qa@example.org", domain="example.org", mx_host="smtp.google.com",
                    mx_records=[], next_retry_at=utc_now_naive()+timedelta(hours=1), last_outcome="timeout"))
        session.commit()
    for org in (77, 78):
        with organization_scope(org), WorkspaceSession(engine) as session:
            db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute))
            response = Response()
            first = await live_status(response, db, "no-admin")
            assert first["active"] == first["pending"] == (org == 77)
            assert response.headers["cache-control"] == "private, no-store"
            assert "keys" not in first["versions"] and "health" not in first["versions"]
            assert "example.org" not in str(first)
            assert db.execute.await_count == 1
            sql = str(db.execute.await_args.args[0]).lower()
            assert "emails" not in sql and "job_results" not in sql and "count(" not in sql
            assert await live_status(response, db, "no-admin") == first
            if org == 77:
                session.execute(update(SmtpRetryQueue).values(status="completed"))
                session.commit()
                last = await live_status(response, db, "no-admin")
                assert last["active"] and not last["pending"]
                assert first["versions"]["retries"] != last["versions"]["retries"]
                assert first["versions"]["results"] == last["versions"]["results"]
    engine.dispose()


@pytest.mark.asyncio
async def test_commit_invalidates_history_and_dashboard_without_ttl_wait():
    reads = []
    @cache.cached_read(60)
    async def report(db):
        reads.append("report")
    @cache.cached_read(60, scope="history")
    async def jobs(db):
        reads.append("jobs")
    with organization_scope(93):
        session = SimpleNamespace(info={})
        original = cache.live_revisions(93)
        other = cache.live_revisions(94)
        await report(db=session)
        await jobs(db=session)
        cache._mark_change(session, "jobs")
        cache._discard_changes(session)
        assert original == cache.live_revisions(93)
        for table in ("smtp_retry_queue", "jobs", "emails", "api_key_usage_logs"):
            cache._mark_change(session, table)
            cache._invalidate(session)
            await report(db=session)
            await jobs(db=session)
        assert reads == ["report", "jobs", "jobs", "report", "jobs", "report"]
        assert cache.live_revisions(94) == other
        assert cache.live_revisions(93)["usage"] != original["usage"]


@pytest.mark.asyncio
async def test_changes_during_a_slow_read_are_not_cached():
    calls = []
    @cache.cached_read(60)
    async def report(db):
        calls.append(1)
        if len(calls) == 1:
            cache.publish(83, "results")
        return len(calls)
    with organization_scope(83):
        assert [await report(db=None) for _ in range(3)] == [1, 2, 2]
