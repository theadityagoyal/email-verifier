from datetime import timedelta
import os
from threading import Event
from unittest.mock import AsyncMock
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from models.tenant import WorkspaceSession

from models.database import SyncSessionLocal, sync_engine
from models.identity import organizations
from models.models import Email, Job, JobStatus, SmtpRetryQueue
from models.tenant import organization_id, organization_scope
from services import bulk_dns, email_service
from services.retry_progress import job_retry_progress
from tasks import retry_scheduler as scheduler
from utils.executor import BulkExecutor
from utils.timezone import utc_now_naive
from validators import smtp_policy
from validators.smtp_validator import SmtpOutcome, SmtpResult


@pytest.mark.asyncio
async def test_single_check_gets_first_turn_then_bulk_is_served(monkeypatch):
    engine = create_engine("sqlite://")
    SmtpRetryQueue.__table__.create(engine)
    now = utc_now_naive()
    monkeypatch.setattr(scheduler, "_last_single", set())
    monkeypatch.setattr(scheduler, "_last_lane", {})
    monkeypatch.setattr(smtp_policy, "_budgets", {})
    with organization_scope(40), WorkspaceSession(engine) as session:
        for i, job_id in enumerate(["old", "old", None, None], start=1):
            session.add(SmtpRetryQueue(id=i, email=f"qa{i}@example.org", job_id=job_id,
                mx_host="smtp.google.com", domain="example.org", mx_records=["smtp.google.com"],
                next_retry_at=now - timedelta(minutes=20-i), last_outcome="rate_limited"))
        session.commit()
        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute),
                             scalars=AsyncMock(side_effect=session.scalars))
        for expected in (3, 1, 4, 2):
            row, = await scheduler._fetch_due_retries(db, 1)
            assert row.id == expected
            row.status = "completed"
            session.commit()
    engine.dispose()


@pytest.mark.asyncio
async def test_one_second_rounding_does_not_lose_first_recovery_slot(monkeypatch):
    engine = create_engine("sqlite://")
    SmtpRetryQueue.__table__.create(engine)
    now = utc_now_naive().replace(microsecond=0)
    monkeypatch.setattr(scheduler, "utc_now_naive", lambda: now)
    monkeypatch.setattr(scheduler, "_last_single", set())
    monkeypatch.setattr(scheduler, "_last_lane", {})
    monkeypatch.setattr(scheduler, "_recovery_after", {})
    monkeypatch.setattr(smtp_policy, "_budgets", {})
    host = "smtp.google.com"
    smtp_policy.budget_for(host).penalty = 2
    with organization_scope(40), WorkspaceSession(engine) as session:
        for i, job in enumerate(["bulk", None]):
            route = host if job else "gmail-smtp-in.l.google.com"
            session.add(SmtpRetryQueue(id=i+1, email=f"qa{i}@example.org", job_id=job,
                mx_host=route, domain="example.org", mx_records=[route],
                next_retry_at=now + timedelta(seconds=i), last_outcome="rate_limited"))
        session.commit()
        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute),
                             scalars=AsyncMock(side_effect=session.scalars))
        assert await scheduler._fetch_due_retries(db, 4) == []
        assert not scheduler._recovery_after
        now += timedelta(seconds=1)
        first, = await scheduler._fetch_due_retries(db, 4)
        assert first.job_id is None
    engine.dispose()


@pytest.mark.asyncio
async def test_status_reads_only_and_does_not_charge_or_leak(monkeypatch):
    from api.v1.endpoints import verify
    from fastapi import HTTPException
    from models.models import EmailStatus
    from schemas.schemas import EmailVerifyRequest
    from fastapi.encoders import jsonable_encoder

    engine = create_engine("sqlite://")
    Email.__table__.create(engine)
    SmtpRetryQueue.__table__.create(engine)
    monkeypatch.setattr(verify, "single_charge", AsyncMock())
    monkeypatch.setattr(verify, "verify_email", AsyncMock())
    monkeypatch.setattr(verify, "enrich_rows", AsyncMock())
    monkeypatch.setattr(smtp_policy, "_budgets", {})
    payload = EmailVerifyRequest(email="Test@example.org")
    with organization_scope(81), WorkspaceSession(engine) as session:
        row = Email(id=1, email=payload.email, domain="example.org", syntax_valid=True,
                    status=EmailStatus.uncertain, verified_at=utc_now_naive())
        pending = SmtpRetryQueue(id=1, email=payload.email, mx_host="smtp.google.com",
            domain="example.org", mx_records=["smtp.google.com"], next_retry_at=utc_now_naive(),
            last_outcome="rate_limited")
        session.add_all([row, pending])
        session.commit()
        db = SimpleNamespace(scalar=AsyncMock(side_effect=session.scalar))
        smtp_policy.budget_for("smtp.google.com").observe_block("ip_reputation")
        result = await verify.verification_status(payload, db)
        assert result["pending"] and result["cooldown_seconds"] > 0
        pending.status = "completed"
        row.status = EmailStatus.verified
        session.commit()
        result = jsonable_encoder(await verify.verification_status(payload, db))
        assert not result["pending"] and result["row"]["result"] == "safe"
    with organization_scope(82), WorkspaceSession(engine) as session:
        with pytest.raises(HTTPException) as error:
            await verify.verification_status(payload, SimpleNamespace(scalar=AsyncMock(side_effect=session.scalar)))
        assert error.value.status_code == 404
    verify.verify_email.assert_not_called()
    verify.single_charge.assert_not_called()
    engine.dispose()


def test_bulk_dispatch_rotates_organizations_and_honors_cancellation():
    gate = Event()
    seen = []
    with BulkExecutor(1) as pool:
        pool.submit(gate.wait, 5)
        for org in [1, 1, 1, 2, 2, 3]:
            with organization_scope(org):
                last = pool.submit_check(lambda: seen.append(organization_id()))
        assert last.cancel()
        gate.set()
    assert seen == [1, 2, 1, 2, 1]


@pytest.mark.asyncio
async def test_rotating_single_free_slot_across_200_organizations(monkeypatch):
    seen = []
    monkeypatch.setattr(scheduler, "_inflight", scheduler.MAX_INFLIGHT_RETRIES - 1)
    monkeypatch.setattr(scheduler, "_retry_scheduler_stop", Event())
    monkeypatch.setattr(scheduler, "_due_organizations", lambda: list(range(1, 201)))
    claim = AsyncMock(return_value=[object()])
    monkeypatch.setattr(scheduler, "_claim_due_retries", claim)
    monkeypatch.setattr(scheduler, "_submit_entry", lambda *_: seen.append(organization_id()) or True)
    previous = None
    for _ in range(201):
        previous = await scheduler._dispatch(None, previous)
    assert seen == [*range(1, 201), 1]
    assert all(c.kwargs["limit"] == 1 for c in claim.await_args_list)


@pytest.mark.asyncio
async def test_fresh_dns_is_isolated_and_invalidated():
    fetch = AsyncMock(return_value=bulk_dns.DnsRecords(True, ("mx.example.org",), True, False, utc_now_naive()))
    with organization_scope(634):
        for fresh, reused in [(False, False), (True, False), (True, True)]:
            _, hit = await bulk_dns.lookup("sheet", "example.org", fetch, fresh=fresh)
            assert hit == reused
        bulk_dns.invalidate(job_id="sheet")
        assert not any(key[:2] == (634, "sheet") for key in bulk_dns._answers)
        assert fetch.await_count == 2


def test_recovery_restarts_cautiously_after_a_new_limit():
    budget = smtp_policy.ProviderBudget()
    for code, outcome, count, expected in [(421, SmtpOutcome.RATE_LIMITED, 1, 30),
                                            (250, SmtpOutcome.VALID, 5, 15),
                                            (421, SmtpOutcome.RATE_LIMITED, 1, 30)]:
        budget.rate_until = 0
        for _ in range(count):
            budget.active = 1
            budget.release(SmtpResult(outcome, code, "", False, False), 6)
        assert budget.recovery_interval() == expected


@pytest.mark.skipif(os.getenv("TEST_TENANTS") != "1", reason="Disposable MySQL required")
@pytest.mark.asyncio
async def test_deferred_first_check_and_legacy_queue_keep_full_retry_budget(monkeypatch):
    mx = "smtp.google.com"
    monkeypatch.setattr(smtp_policy, "_budgets", {})
    monkeypatch.setattr(scheduler.settings, "SMTP_CHECKS_PAUSED", False)
    monkeypatch.setattr(scheduler.settings, "SMTP_RETRY_ENABLED", True)
    monkeypatch.setattr(scheduler.settings, "SMTP_RETRY_MAX_ATTEMPTS", 1)
    monkeypatch.setattr(email_service, "is_disposable", lambda _: False)
    monkeypatch.setattr(scheduler, "is_disposable", lambda _: False)
    monkeypatch.setattr(email_service, "_lookup_dns", AsyncMock(
        return_value=bulk_dns.DnsRecords(True, (mx,), True, False, utc_now_naive())))
    for name in ("async_get_spf_record", "async_get_dmarc_record"):
        monkeypatch.setattr(scheduler, name, AsyncMock(return_value=None))
    deferred = SmtpResult(SmtpOutcome.RATE_LIMITED, 0, "", False, False,
                          {"stage": "queue", "reason": "local_capacity", "replies": []})
    monkeypatch.setattr(email_service, "async_verify_smtp", AsyncMock(return_value=deferred))
    key = uuid4().hex
    with sync_engine.begin() as conn:
        org = conn.execute(organizations.insert().values(slug=key, name="Scheduling")).inserted_primary_key[0]
    with organization_scope(org):
        with SyncSessionLocal() as db:
            db.add(Job(job_id=key, status=JobStatus.processing, total=2))
            db.commit()
        for address in ["one@example.org", "two@example.org"]:
            item = await email_service.verify_email(address, job_id=key, force_fresh=True)
            assert item.result == "unknown" and item.smtp_checked_at is None
        with SyncSessionLocal() as db:
            rows = list(db.scalars(select(SmtpRetryQueue)))
            assert [r.attempt for r in rows] == [0, 0]
            rows[0].attempt = 1  # Simulate a first check queued before the upgrade.
            for row in rows:
                row.next_retry_at = utc_now_naive() - timedelta(seconds=1)
            db.commit()
        async with scheduler.AsyncSessionLocal() as db:
            progress = await job_retry_progress(db, key)
            assert progress["awaiting_first_check"] == 2 and progress["awaiting_retry"] == 0
        assert org in scheduler._due_organizations()
        leased = await scheduler._claim_due_retries(2)
        assert len(leased) == 2
        transient = SmtpResult(SmtpOutcome.TIMEOUT, 0, "", False, False, {"reason": "timeout"})
        monkeypatch.setattr(scheduler, "async_verify_smtp", AsyncMock(return_value=transient))
        for entry in leased:
            await scheduler._retry_one(entry)
        async with scheduler.AsyncSessionLocal() as db:
            progress = await job_retry_progress(db, key)
            assert progress["awaiting_first_check"] == 0 and progress["awaiting_retry"] == 2
        confirmed = SmtpResult(SmtpOutcome.VALID, 250, "", False, False, {"provider": "Google"})
        monkeypatch.setattr(scheduler, "async_verify_smtp", AsyncMock(return_value=confirmed))
        with SyncSessionLocal() as db:
            rows = list(db.scalars(select(SmtpRetryQueue)))
            assert all(r.attempt == 1 and r.status == "pending" for r in rows)
        for row in rows:
            await scheduler._retry_one(row)
        with SyncSessionLocal() as db:
            assert list(db.scalars(select(Email.verdict))) == ["safe", "safe"]
            assert list(db.scalars(select(SmtpRetryQueue.status))) == ["completed", "completed"]
