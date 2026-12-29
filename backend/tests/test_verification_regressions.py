"""Synthetic verification and concurrency checks. Never contact a mailbox."""
import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI

from api.external.v1.endpoints import verify as external
from api.v1.endpoints import dashboard, verify
from models.models import Email, EmailStatus
from models.tenant import organization_scope
from schemas.schemas import EmailVerifyRequest
from services import bulk_dns, email_service as service
from validators.smtp_validator import SmtpOutcome, SmtpResult


def fake_session():
    session = AsyncMock()
    session.__aenter__.return_value = session
    return session


@pytest.mark.asyncio
async def test_late_duplicate_request_does_not_overwrite_committed_check(monkeypatch):
    session = fake_session()
    started, finish = asyncio.Event(), asyncio.Event()

    async def during_history(*args):
        started.set()
        await finish.wait()

    session.scalar.side_effect = during_history
    save = AsyncMock()
    monkeypatch.setattr(service, "verification_session", lambda: session)
    monkeypatch.setattr(service, "is_disposable", lambda _: False)
    monkeypatch.setattr(service, "_persist_result", save)
    monkeypatch.setattr(service, "async_check_domain_exists", AsyncMock(return_value=False))
    monkeypatch.setattr(external, "log_api_usage", AsyncMock())
    payload = EmailVerifyRequest(email="qa@example.org", force_fresh=True)
    one = asyncio.create_task(verify.verify_email_endpoint(payload))
    await asyncio.wait_for(started.wait(), 2)
    two = asyncio.create_task(external.external_verify_email(payload, api_key=SimpleNamespace(id=1)))
    await asyncio.sleep(0)
    finish.set()
    first, second = await asyncio.gather(one, two)
    assert first.status == EmailStatus.invalid and second["data"]["status"] == "invalid"
    save.assert_awaited_once()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_commits_return_503_and_never_log_success(monkeypatch):
    session = fake_session()
    session.commit.side_effect = TimeoutError("commit failed")
    monkeypatch.setattr(service, "verification_session", lambda: session)
    monkeypatch.setattr(service, "async_upsert_email", AsyncMock())
    monkeypatch.setattr(service, "_schedule_smtp_retry", AsyncMock())
    monkeypatch.setattr(service.asyncio, "sleep", AsyncMock())
    log = AsyncMock()
    monkeypatch.setattr(external, "log_api_usage", log)
    app = FastAPI()
    app.include_router(verify.router)
    app.include_router(external.router)
    # Isolate the result commit failure from the separate request-credit transaction.
    app.dependency_overrides[verify.meter_check] = lambda: None
    app.dependency_overrides[external.meter_check] = lambda: None
    app.dependency_overrides[external.rate_limit_verify] = lambda: SimpleNamespace(id=1)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for path in ("/verify-email", "/verify"):
            res = await client.post(path, json={"email": "broken@@example.org"})
            assert res.status_code == 503
        assert res.json()["success"] is False
        log.assert_awaited_once_with(1, "verify", 503)
        assert session.commit.await_count == 6


@pytest.mark.asyncio
async def test_bulk_shares_dns_but_checks_each_mailbox_and_honors_fresh(monkeypatch):
    monkeypatch.setattr(service.settings, "RESULT_REUSE_ENABLED", True)
    monkeypatch.setattr(service.settings, "DNS_MX_TTL_DAYS", 1)
    monkeypatch.setattr(service, "is_disposable", lambda _: False)
    monkeypatch.setattr(service, "_persist_result", AsyncMock())
    monkeypatch.setattr(service, "_fetch_existing_email", AsyncMock(return_value=(None, [])))
    lookups = []
    for name, value in (("async_check_domain_exists", True), ("async_get_mx_records", ["mx.example.org"]),
                        ("async_get_spf_record", None), ("async_get_dmarc_record", None)):
        lookup = AsyncMock(return_value=value)
        monkeypatch.setattr(service, name, lookup)
        lookups.append(lookup)
    smtp = AsyncMock(return_value=SmtpResult(SmtpOutcome.VALID, 250, "", False, False, {}))
    monkeypatch.setattr(service, "async_verify_smtp", smtp)
    with organization_scope(40):
        checks = await asyncio.gather(*(
            service.verify_email(f"qa{i}@example.org", job_id="dns-batch") for i in range(100)))
        assert all(item.result == "safe" for item in checks)
        assert sum(item.dns_reused for item in checks) == 99
        assert len({item.dns_checked_at for item in checks}) == 1
        assert smtp.await_count == 100 and all(fn.await_count == 1 for fn in lookups)
        await service.verify_email("fresh@example.org", job_id="dns-batch", force_fresh=True)
        await service.verify_email("new@example.org", job_id="another")
    with organization_scope(41):
        await service.verify_email("new@example.org", job_id="dns-batch")
    assert all(fn.await_count == 4 for fn in lookups)


@pytest.mark.asyncio
async def test_bulk_dns_concurrency_expiration_and_transient_failures(monkeypatch):
    now = [0]
    monkeypatch.setattr(bulk_dns, "monotonic", lambda: now[0])
    started, release = asyncio.Event(), asyncio.Event()
    good = bulk_dns.DnsRecords(True, ("mx.example.org",), True, False, datetime.now())
    bad = good._replace(mx=None)

    async def slow(_):
        started.set()
        await release.wait()
        return good

    fetch = AsyncMock(side_effect=slow)
    args = ("test-race", "example.org", fetch)
    owner = asyncio.create_task(bulk_dns.lookup(*args))
    await started.wait()
    waiter = asyncio.create_task(bulk_dns.lookup(*args))
    await asyncio.sleep(0)
    release.set()
    assert await owner == (good, False)
    assert await waiter == (good, True)
    fetch.assert_awaited_once()
    now[0] += bulk_dns._TTL_SECONDS + 1
    fetch.side_effect = [bad, good]
    assert await bulk_dns.lookup(*args) == (bad, False)
    assert await bulk_dns.lookup(*args) == (good, False)


@pytest.mark.asyncio
async def test_delete_address_with_slash_via_query_and_legacy_path():
    db = AsyncMock()
    db.add = Mock()
    result = Mock()
    result.scalar_one_or_none.return_value = object()
    db.execute.return_value = result
    app = FastAPI()
    app.include_router(dashboard.router)
    app.dependency_overrides[dashboard.get_db] = lambda: db
    email = "qa/dev+sales@example.org"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for path in ("/emails?email=", "/emails/"):
            res = await client.delete(path + quote(email, safe=""))
            assert res.status_code == 200 and res.json()["email"] == email
    assert db.delete.await_count == 2


def test_model_has_one_verification_date_index():
    assert len([idx for idx in Email.__table__.indexes if idx.name == "ix_emails_verified_at"]) == 1


@pytest.mark.asyncio
async def test_bulk_dns_workers_on_different_event_loops_share_the_same_check():
    from threading import Event
    started, finish = Event(), Event()
    records = bulk_dns.DnsRecords(True, ("mx.example.org",), False, False, datetime.now())

    async def fetch(_):
        started.set()
        assert await asyncio.to_thread(finish.wait, 5)
        return records

    with organization_scope(98):
        owner = asyncio.create_task(asyncio.to_thread(
            asyncio.run, bulk_dns.lookup("threads", "example.org", fetch)))
        try:
            assert await asyncio.to_thread(started.wait, 3)
            follower = asyncio.create_task(bulk_dns.lookup("threads", "example.org", fetch))
            await asyncio.sleep(0)
            assert not follower.done()
        finally:
            finish.set()
        assert await owner == (records, False)
        assert await follower == (records, True)
