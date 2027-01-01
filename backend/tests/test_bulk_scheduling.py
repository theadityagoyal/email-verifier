from datetime import timedelta
import os
from threading import Event
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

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
