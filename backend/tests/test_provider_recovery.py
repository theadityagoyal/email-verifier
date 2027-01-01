"""Exercise real admission, recovery and queue paths without live mail traffic."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import create_engine

from models.models import SmtpRetryQueue
from models.tenant import WorkspaceSession, organization_scope
from services import email_service
from tasks import retry_scheduler as scheduler
from utils.timezone import utc_now_naive
from validators import smtp_policy as policy
from validators.smtp_attempts import before_recipient, transport_count, transport_record
from validators.smtp_validator import SmtpOutcome, SmtpResult

GOOGLE = "gmail-smtp-in.l.google.com"
WORKSPACE = "aspmx.l.google.com"


def result(outcome="valid", stage="target", code=250):
    replies = [{"stage": stage, "code": code, "enhanced": "4.7.28" if code == 421 else None}]
    return SmtpResult(SmtpOutcome(outcome), code, "", False, False,
                      {"stage": stage, "replies": replies, "reason": outcome})


@pytest.fixture
def clock(monkeypatch):
    now = [100.]
    monkeypatch.setattr(policy, "monotonic", lambda: now[0])
    monkeypatch.setattr(policy, "time", lambda: 5000 + now[0])
    monkeypatch.setattr(policy, "_directory", None)
    monkeypatch.setattr(policy, "_budgets", {})
    for key, value in dict(SMTP_CHECKS_PAUSED=False, SMTP_RETRY_ENABLED=True,
                           SMTP_PROVIDER_WAIT=0, SMTP_PROVIDER_CONCURRENCY=4,
                           SMTP_PROVIDER_STARTS_PER_SECOND=4).items():
        monkeypatch.setattr(policy.settings, key, value)
    return now


def test_pacing_concurrent_callers_and_idle(clock):
    b = policy.budget_for(GOOGLE)
    assert b is policy.budget_for(WORKSPACE)
    with ThreadPoolExecutor(8) as pool:
        for tick in range(4):
            assert sum(pool.map(b.acquire, range(16))) == 1
            clock[0] += .249
            assert not b.acquire()
            clock[0] = 100 + (tick + 1) / 4
        assert not b.acquire()  # all four slots still in flight
        assert policy.budget_for("mx.zoho.eu").acquire()
        for _ in range(4):
            b.release(result(), 6)
        clock[0] += 600
        assert sum(pool.map(b.acquire, range(16))) == 1


def test_crash_restore_one_probe_and_window_history(clock, tmp_path, monkeypatch):
    policy.start_cooldowns(tmp_path)
    b = policy.budget_for(GOOGLE)
    for _ in range(3):
        assert b.acquire()
        b.release(result(), 6)
        clock[0] += .25
    for level, delay in enumerate((300, 600, 1200, 2400, 3600, 3600), 1):
        assert b.acquire(str(level))
        b.release(result("rate_limited", "connect", 421), 6, str(level))
        assert b.pause_seconds() == delay
        # No shutdown save. Simulate losing process memory and restarting.
        monkeypatch.setattr(policy, "_budgets", {})
        policy.restore_cooldowns(tmp_path)
        b = policy.budget_for(WORKSPACE)
        assert b.penalty == min(level, 5) and not b.acquire()
        clock[0] += delay
    events = [json.loads(x) for x in (tmp_path / ".smtp-windows.jsonl").read_text().splitlines()]
    assert [e["recipient_checks"] for e in events] == [3, 0, 0, 0, 0, 0]
    assert events[0]["enhanced"] == "4.7.28" and events[0]["stage"] == "connect"
    assert [e["end"] - e["start"] for e in events] == [300, 600, 1200, 2400, 3600, 3600]
    assert b.acquire("one")
    clock[0] += 45
    assert not b.acquire("two")
    b.release(result("timeout", "connect", 0), 6, "one")
    monkeypatch.setattr(policy, "_budgets", {})
    policy.restore_cooldowns(tmp_path)
    b = policy.budget_for(GOOGLE)
    assert b.recovery_wait() == 30
    clock[0] += 30
    assert not b.acquire("one") and b.acquire("two")
    b.release(result("unknown", "helo", 451), 6, "two")
    assert b.recovery_wait() == 60 and b.successes == 0
    clock[0] += 60
    assert b.acquire("three")
    b.release(result("invalid", "target", 550), 6, "three")
    assert not b.probe_required and b.successes == 1
    assert "three" not in (tmp_path / ".provider-pauses.json").read_text()


@pytest.mark.asyncio
async def test_recovery_chooses_another_row(clock, monkeypatch):
    now = utc_now_naive()
    monkeypatch.setattr(scheduler, "_recovery_after", {})
    monkeypatch.setattr(scheduler, "_last_single", set())
    monkeypatch.setattr(scheduler, "_last_lane", {})
    b = policy.budget_for(GOOGLE)
    b.probe_required = True
    assert b.acquire("a@example.org")
    b.release(result("timeout", "connect", 0), 6, "a@example.org")
    clock[0] += 30
    engine = create_engine("sqlite://")
    SmtpRetryQueue.__table__.create(engine)
    with organization_scope(1), WorkspaceSession(engine) as session:
        for i, address in enumerate(("a@example.org", "b@example.org"), 1):
            session.add(SmtpRetryQueue(id=i, email=address, domain="example.org", mx_host=GOOGLE,
                        mx_records=[GOOGLE], last_outcome="timeout", next_retry_at=now - timedelta(seconds=10)))
        session.commit()
        db = NS(execute=AsyncMock(side_effect=session.execute), scalars=AsyncMock(side_effect=session.scalars))
        row, = await scheduler._fetch_due_retries(db, 4)
        assert row.id == 2
    engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["connect", "helo", "mail", "resolve", "mx"])
async def test_transport_budget_survives_lease_and_never_charges_mailbox(stage, clock, monkeypatch):
    failure = result("timeout" if stage in ("resolve", "mx") else "rate_limited",
                     stage, 0 if stage in ("resolve", "mx") else 421)
    routes = [] if stage == "mx" else [GOOGLE]
    item = NS(result="unknown", email="one@example.org", domain="example.org", disposable=False,
              smtp_outcome=failure.outcome.value, smtp_diagnostics=failure.diagnostics,
              mx_records=routes, smtp_response_code=failure.smtp_code,
              reason_code="DNS_UNAVAILABLE" if not routes else "TEMPORARY")
    db = NS(scalars=AsyncMock(return_value=Mock(all=lambda: [])), add=Mock())
    await email_service._schedule_smtp_retry(db, item, "job", utc_now_naive())
    row = db.add.call_args.args[0]
    assert row.attempt == 0 and transport_count(row.last_response) == 1
    row.attempt = 2  # previously checked mailbox must also retain its budget
    monkeypatch.setattr(scheduler, "_still_unresolved", AsyncMock(return_value=True))
    monkeypatch.setattr(scheduler, "AsyncSessionLocal", lambda: AsyncMock())
    monkeypatch.setattr(scheduler, "async_verify_smtp", AsyncMock(return_value=failure))
    monkeypatch.setattr(email_service, "_lookup_dns", AsyncMock(return_value=NS(mx=None, exists=True)))
    update = AsyncMock()
    monkeypatch.setattr(scheduler, "_update_queue_entry", update)
    for count in range(2, 6):
        await scheduler._retry_one(row)
        args = update.await_args.args
        assert args[2] == 2 and args[4] == ("failed" if count == 5 else "pending")
        row.last_response = args[7]
        assert transport_count(row.last_response) == count
    if not routes:
        scheduler.async_verify_smtp.assert_not_called()


def test_mail_reset_and_mx_fallback_preserve_target_evidence():
    assert not before_recipient({"stage": "mail", "replies": [{"stage": "target"}]})
    assert not before_recipient({"stage": "connect", "recipient_attempted": True})
    assert not before_recipient({"stage": "queue"})
    assert transport_count("legacy reply") == 0
    assert transport_count(transport_record({"stage": "connect"}, 3)) == 3


def test_recovery_mx_fallback_cannot_hide_transport_failure(clock, monkeypatch):
    from validators import smtp_validator
    b = policy.budget_for(GOOGLE)
    b.probe_required = True
    check = Mock(return_value=result("timeout", "connect", 0))
    monkeypatch.setattr(smtp_validator, "_smtp_check", check)
    actual = smtp_validator.verify_smtp("one@example.org", [GOOGLE, WORKSPACE])
    assert before_recipient(actual.diagnostics)
    assert actual.diagnostics["remaining_seconds"] == 60
    check.assert_called_once()


@pytest.mark.asyncio
async def test_dns_recovers_under_lease_before_smtp(clock, monkeypatch):
    entry = NS(id=1, email="a@example.org", domain="example.org", job_id="j", attempt=0,
               max_attempts=4, mx_host="", mx_records=[], lease_until=utc_now_naive())
    monkeypatch.setattr(scheduler, "_still_unresolved", AsyncMock(return_value=True))
    monkeypatch.setattr(scheduler, "AsyncSessionLocal", lambda: AsyncMock())
    monkeypatch.setattr(scheduler, "async_verify_smtp", AsyncMock())
    monkeypatch.setattr(email_service, "_lookup_dns", AsyncMock(return_value=NS(mx=(GOOGLE,), exists=True)))
    update = AsyncMock()
    monkeypatch.setattr(scheduler, "_update_queue_entry", update)
    await scheduler._retry_one(entry)
    scheduler.async_verify_smtp.assert_not_called()
    assert update.await_args.args[2] == 0 and update.await_args.args[4] == "pending"
    assert update.await_args.kwargs == dict(routes=[GOOGLE], lease_until=entry.lease_until)
