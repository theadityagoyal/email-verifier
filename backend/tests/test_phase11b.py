import asyncio
from datetime import timedelta
from utils.timezone import utc_now_naive
from types import SimpleNamespace as NS
from unittest.mock import Mock, AsyncMock

import pytest

from models.tenant import organization_scope
from services.retry_progress import retry_summary
from tasks import retry_scheduler as scheduler
from utils.verification_lock import share_verification
from validators import smtp_policy as policy


@pytest.mark.asyncio
async def test_duplicate_check_shares_only_matching_org_job_and_freshness():
    calls = []
    gate = asyncio.Event()

    @share_verification
    async def verify(email, job_id, force_fresh):
        calls.append(email)
        await gate.wait()
        return NS(model_copy=lambda deep: NS())

    with organization_scope(1):
        tasks = [asyncio.create_task(verify("a@example.org", "a")) for _ in range(50)]
        tasks.append(asyncio.create_task(verify("A@example.org", "a", True)))
        tasks.append(asyncio.create_task(verify("a@example.org", "b")))
    with organization_scope(2):
        tasks.append(asyncio.create_task(verify("a@example.org", "a")))
    await asyncio.sleep(0)
    tasks[1].cancel()
    gate.set()
    result = await asyncio.gather(*tasks, return_exceptions=True)
    assert len(calls) == 4
    assert sum(isinstance(x, BaseException) for x in result) == 1
    assert isinstance(result[1], asyncio.CancelledError)
    with organization_scope(1):
        await verify("a@example.org", "a")
    assert len(calls) == 5


@pytest.mark.asyncio
async def test_no_retry_for_resolved_or_outdated_lease(monkeypatch):
    entry = NS(id=8, email="a@example.org", attempt=1, job_id="a",
               mx_records=["mx.example.org"], lease_until=utc_now_naive())
    row = NS(**vars(entry), next_retry_at=entry.lease_until)
    email = NS(verdict="safe", job_id="a", smtp_diagnostics={}, smtp_outcome="valid")
    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(scheduler, "AsyncSessionLocal", lambda: session)
    retire = AsyncMock()
    monkeypatch.setattr(scheduler, "_update_queue_entry", retire)
    def record(value):
        return Mock(first=lambda: value)
    session.execute.side_effect = [record(row), record(email)]
    assert not await scheduler._still_unresolved(entry)
    assert retire.await_args.args[-1] == "superseded"
    row.next_retry_at += timedelta(minutes=1)
    session.execute.side_effect = [record(row)]
    assert not await scheduler._still_unresolved(entry)
    assert retire.await_count == 1
    row.next_retry_at = entry.lease_until
    email.verdict = "unknown"
    email.smtp_outcome = "timeout"
    session.execute.side_effect = [record(row), record(email)]
    assert await scheduler._still_unresolved(entry)


def test_cooling_google_does_not_hide_other_routes(monkeypatch):
    monkeypatch.setattr(policy, "_budgets", {})
    google = "gmail-smtp-in.l.google.com"
    routes = [(google, 0), ("aspmx.l.google.com", 1), ("mx.zoho.eu", 2),
              ("mail.protonmail.ch", 3)]
    lanes = scheduler._provider_order(routes, None)
    assert lanes[0][0] == "Google" and len(lanes[0][1]) == 2
    assert scheduler._provider_order(routes, "Google")[0][0] != "Google"
    policy.budget_for(google).observe_block("spamhaus")
    assert {x[0] for x in scheduler._provider_order(routes, None)} == {"Zoho", "Proton Mail"}


@pytest.mark.asyncio
async def test_scheduler_skips_a_large_blocked_provider(monkeypatch):
    monkeypatch.setattr(policy, "_budgets", {})
    monkeypatch.setattr(scheduler, "_last_lane", {})
    google = "gmail-smtp-in.l.google.com"
    policy.budget_for(google).observe_block("spamhaus")
    db = AsyncMock()
    db.execute.return_value = Mock(all=lambda: [(google, 0), ("mx.zoho.eu", 1)])
    db.scalars.return_value = Mock(all=lambda: ["available"])
    with organization_scope(7):
        assert await scheduler._fetch_due_retries(db, 4) == ["available"]
    sql = str(db.scalars.await_args.args[0].compile(compile_kwargs={"literal_binds": True}))
    assert "mx.zoho.eu" in sql and google not in sql
    delay = str(db.execute.await_args.args[0].compile(compile_kwargs={"literal_binds": True}))
    assert "UPDATE" in delay and google in delay and "next_retry_at" in delay and "attempt" not in delay


def test_progress_respects_cooldowns_and_no_false_finish_time(monkeypatch):
    monkeypatch.setattr(policy, "_budgets", {})
    now = utc_now_naive()
    host = "smtp.google.com"
    rows = [(host, "pending", 100, 90, now, now + timedelta(seconds=300), 0),
            (host, "failed", 2, 2, now, now, 2),
            (host, "completed", 4, 4, now, now, 4),
            (host, "superseded", 1, 1, now, now, 1)]
    result = retry_summary(rows, now, False, 4, 30)
    assert result["finished"] == 6 and result["exhausted"] == 2
    assert result["pending"] == 100 and result["superseded"] == 1
    assert result["eta_seconds"] == 15000
    assert result["minimum_seconds"] == 720
    assert retry_summary(rows[:1], now, False, 4, 30)["eta_seconds"] is None
    assert retry_summary(rows, now, True, 4, 30)["minimum_seconds"] is None
    policy.budget_for(host).observe_block("spamhaus")
    result = retry_summary(rows, now, False, 4, 30)
    assert result["eta_seconds"] is None
    assert result["providers"][0]["eligible"] == 0
    assert result["providers"][0]["cooling"] == 100
