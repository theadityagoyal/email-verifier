import os
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from main import app
from models.database import ApiSession, api_engine, SyncSessionLocal
from models.models import Email, Job, JobStatus
from models.tenant import organization_ids, organization_scope
from services.domain_service import async_upsert_email_processing, async_upsert_domain
from utils.timezone import utc_now_naive


@pytest.mark.parametrize("case", ["disconnect", "persistent", "unrelated"])
def test_directory_read_reconnects_once(monkeypatch, case):
    from models import database
    first, second = MagicMock(), MagicMock()
    connect = MagicMock(side_effect=[first, second])
    monkeypatch.setattr(database.sync_engine, "connect", connect)
    error = OperationalError(None, None, OSError(), connection_invalidated=case != "unrelated")
    first.__exit__.side_effect = error
    second.__enter__.return_value.scalars.return_value = [1, 2]
    if case == "disconnect":
        assert organization_ids() == [1, 2]
    else:
        second.__exit__.side_effect = error
        with pytest.raises(OperationalError):
            organization_ids()
    assert connect.call_count == (1 if case == "unrelated" else 2)


@pytest.mark.asyncio
async def test_dashboard_requires_session():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for path in ["config/status-mapping", "admin/api-keys", "dashboard/overview", "notifications", "auth/members"]:
            assert (await client.get("/api/v1/" + path)).status_code == 401
    with SyncSessionLocal() as db, pytest.raises(RuntimeError, match="Organization context"):
        db.execute(select(Email))


@pytest.mark.skipif(os.getenv("TEST_TENANTS") != "1", reason="Requires disposable migrated MySQL")
@pytest.mark.asyncio
async def test_isolated_workspaces(monkeypatch):
    suffix = uuid4().hex[:10]
    account = {"email": "owner@example.org", "password": "test-only-password"}
    member = dict(account, email="member@example.org")
    job = str(uuid4())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1/") as client:
        async def call(method, path, profile=None, status=200, **kwargs):
            headers = {"Authorization": "Bearer " + profile["token"]} if profile else {}
            res = await client.request(method, path, headers=headers, **kwargs)
            assert res.status_code == status, (path, res.status_code, res.text[:250])
            return res

        async def signup(slug):
            payload = dict(account, organization=slug + suffix, name=slug)
            owner = (await call("POST", "auth/signup", status=201, json=payload)).json()
            assert owner["role"] == "admin"
            await call("POST", "auth/signup", status=409, json=dict(payload, email=member["email"]))
            return owner

        a, b = await signup("north"), await signup("south")
        assert a["organization_id"] != b["organization_id"]
        await call("POST", "auth/members", a, 201, json=dict(member, role="admin", organization_id=b["organization_id"]))
        await call("POST", "auth/login", status=401, json=dict(member, organization=b["organization"]))
        user = (await call("POST", "auth/login", json=dict(member, organization=a["organization"]))).json()
        assert user["role"] == "member"
        await call("GET", "admin/api-keys", user, 403)
        await call("GET", "admin/smtp-health", user, 403)
        monkeypatch.setattr("services.smtp_health.identity_health", lambda: {"forward": "public"})
        health = (await call("GET", "admin/smtp-health", a)).json()
        assert set(health) == {"paused", "cooldown_seconds", "providers", "identity"}
        await call("GET", "auth/members", user, 403)
        assert len((await call("GET", "auth/members", b)).json()) == 1
        key = (await call("POST", "admin/api-keys", a, 201, json={"name": "private"})).json()
        assert (await call("GET", "admin/api-keys", b)).json() == []
        await call("POST", "admin/api-keys/" + key["prefix"] + "/revoke", b, 404)
        await call("DELETE", "notifications/clear-all", b)
        assert (await call("GET", "notifications", a)).json()["total"] == 1
        assert (await call("GET", "notifications", b)).json()["total"] == 0
        assert (await call("GET", "notifications/unread-count", a)).json()["unread_count"] == 1
        await call("POST", "notifications/read-all", a)
        assert (await call("GET", "notifications/unread-count", a)).json()["unread_count"] == 0
        assert (await call("GET", "notifications", a)).json()["items"][0]["is_read"]
        for owner, domains in [(a, ["private.org", "common.org"]), (b, ["common.org"])]:
            with organization_scope(owner["organization_id"]):
                async with ApiSession() as db:
                    if owner == a:
                        db.add(Job(job_id=job, file_name="secret.csv", status=JobStatus.completed))
                    for domain in domains:
                        await async_upsert_email_processing(db, "test@" + domain, domain, None, utc_now_naive())
                        await async_upsert_domain(db, domain, [], utc_now_naive())
                    await db.commit()
        for owner, n in [(a, 2), (b, 1), (user, 2), (b, 1)]:
            assert (await call("GET", "dashboard/summary", owner)).json()["total_emails"] == n
            assert (await call("GET", "dashboard/overview", owner)).json()["total"] == n
            assert (await call("GET", "emails", owner)).json()["total"] == n
            assert (await call("GET", "domains/report", owner)).json()["total"] == n
            for path in ["emails", "domains/report", "emails/export", "dashboard/overview", "jobs"]:
                res = await call("GET", path, owner)
                assert res.headers["cache-control"] == "private, no-store"
                assert float(res.headers["x-process-time-ms"]) >= 0
                if path == "emails/export":
                    assert len(res.text.splitlines()) == n + 1
                    assert "test@common.org" in res.text
                if n == 1:
                    assert "private.org" not in res.text and "secret.csv" not in res.text
        from models.models import EmailStatus
        from datetime import timedelta
        with organization_scope(a["organization_id"]):
            async with ApiSession() as db:
                record = await db.scalar(select(Email).where(Email.email == "test@private.org"))
                record.status = EmailStatus.deliverable
                record.verified_at = record.smtp_checked_at = utc_now_naive().replace(microsecond=0)
                record.smtp_outcome = "valid"
                record.mx_found = True
                await async_upsert_domain(db, "private.org", ["tenant.mail.protection.outlook.com"], utc_now_naive())
                await db.commit()
        path = "emails/rows?search=private.org"
        entry = (await call("GET", path, a)).json()[0]
        assert entry["mail_provider"] == "Microsoft 365" and entry["provider_source"] == "mx"
        report = dict(email=entry["email"], verified_at=entry["verified_at"], outcome="hard_bounce")
        await call("POST", "emails/feedback", user, 403, json=report)
        await call("POST", "emails/feedback", b, 404, json=report)
        await call("POST", "emails/feedback", a, 409, json=dict(report, verified_at="2001-01-01T00:00:00"))
        for _ in range(2):
            await call("POST", "emails/feedback", a, json=report)
        saved = (await call("GET", path, a)).json()[0]
        assert saved["delivery_history"]["hard_bounce"] == 1 and saved["result"] == "safe"
        metrics = "emails/provider-metrics"
        assert (await call("GET", metrics, b)).json() == []
        assert (await call("GET", metrics, a)).json()[0]["safe_bounced"] == 1
        await call("POST", "emails/feedback", a, json=dict(report, outcome="delivered"))
        summary = (await call("GET", metrics, a)).json()[0]
        assert summary["reports"] == summary["matched"] == 1
        with organization_scope(a["organization_id"]):
            async with ApiSession() as db:
                record = await db.scalar(select(Email).where(Email.email == "test@private.org"))
                record.verified_at = record.smtp_checked_at = record.verified_at + timedelta(seconds=2)
                record.status = EmailStatus.uncertain
                await db.commit()
        fresh = (await call("GET", path, a)).json()[0]
        assert fresh["delivery_history"]["delivered"] == 1 and fresh["result"] == "unknown"
        report["verified_at"] = fresh["verified_at"]
        await call("POST", "emails/feedback", a, json=dict(report, outcome="soft_bounce"))
        summary = (await call("GET", metrics, a)).json()[0]
        assert summary["reports"] == 2 and summary["comparable"] == 1
        await call("POST", "emails/feedback", a, json=dict(report, outcome="clear"))
        assert (await call("GET", metrics, a)).json()[0]["reports"] == 1

        await call("GET", "jobs/" + job, b, 404)
        await call("DELETE", "jobs/" + job, b, 404)
        await call("DELETE", "emails/test@private.org", b, 404)
        url = "http://test/api/external/v1/jobs/" + job
        assert (await client.get(url, headers={"X-API-Key": key["api_key"]})).status_code == 200
        other = (await call("POST", "admin/api-keys", b, 201, json={"name": "other"})).json()
        assert (await client.get(url, headers={"X-API-Key": other["api_key"]})).status_code == 404
        path = "admin/api-keys/" + key["prefix"]
        await call("DELETE", path, user, 403)
        await call("DELETE", path, b, 404)
        from models.models import ApiKey, ApiKeyUsageLog
        from utils.usage_logger import log_api_usage
        with organization_scope(a["organization_id"]):
            async with ApiSession() as db:
                key_id = await db.scalar(select(ApiKey.id).where(ApiKey.key_prefix == key["prefix"]))
            await log_api_usage(key_id, "verify", 200)
        assert (await call("GET", "admin/api-keys", a)).json()[0]["total_calls"] >= 1
        await call("DELETE", path, a, 204)
        await call("DELETE", path, a, 404)
        assert (await client.get(url, headers={"X-API-Key": key["api_key"]})).status_code == 401
        assert (await call("GET", "admin/api-keys", a)).json() == []
        assert (await call("GET", "admin/api-keys", b)).json()[0]["prefix"] == other["prefix"]
        with organization_scope(a["organization_id"]):
            await log_api_usage(key_id, "verify", 200)
            async with ApiSession() as db:
                assert await db.scalar(select(ApiKeyUsageLog.id).where(ApiKeyUsageLog.api_key_id == key_id)) is None
        await call("POST", "domains/delete", b, json={"domains": ["common.org", "private.org"]})
        assert (await call("GET", "dashboard/summary", a)).json()["total_emails"] == 2
        assert (await call("GET", "dashboard/summary", b)).json()["total_emails"] == 0
        await call("POST", "auth/logout", a, 204)
        await call("GET", "auth/me", a, 401)
    await api_engine.dispose()

    # Persist real decisions in the isolated tenant without contacting an MX.
    from unittest.mock import AsyncMock
    from services import email_service as service
    from validators.smtp_validator import SmtpOutcome, SmtpResult
    from validators.smtp_providers import SMTP_EVIDENCE_VERSION

    mx = "tenant.mail.protection.outlook.com"
    monkeypatch.setattr(service, "is_disposable", lambda _: False)
    for name, value in (("async_check_domain_exists", True), ("async_get_mx_records", [mx]),
                        ("async_get_spf_record", None), ("async_get_dmarc_record", None)):
        monkeypatch.setattr(service, name, AsyncMock(return_value=value))
    with organization_scope(a["organization_id"]):
        for outcome, expected in [
            (SmtpOutcome.UNKNOWN, "unknown"),
            (SmtpOutcome.GATEWAY_ACCEPTED, "unknown"),
            (SmtpOutcome.MAILBOX_DISABLED, "unknown"),
            (SmtpOutcome.VALID, "safe"),
        ]:
            trace = {"provider": "Microsoft 365", "version": SMTP_EVIDENCE_VERSION, "mx_route": [mx], "replies": [{"stage": "target", "code": 250}]}
            smtp = SmtpResult(outcome, 250, "", False, False, trace)
            monkeypatch.setattr(service, "async_verify_smtp", AsyncMock(return_value=smtp))
            result = await service.verify_email("it@example.org", force_fresh=True)
            assert result.result == expected
            with SyncSessionLocal() as db:
                row = db.execute(select(Email.verdict, Email.score, Email.smtp_diagnostics)
                                 .where(Email.email == "it@example.org")).one()
                assert row == (expected, None if expected == "unknown" else 100, trace)

        monkeypatch.setattr(service.settings, "RESULT_REUSE_ENABLED", True)
        monkeypatch.setattr(service.settings, "DNS_MX_TTL_DAYS", 1)
        monkeypatch.setattr(service.settings, "SMTP_TTL_DAYS", 1)
        cached = await service.verify_email("it@example.org")
        assert cached.smtp_reused and cached.result == "safe"
        # A different address can refresh the shared domain MX before this
        # address expires. Never reuse the old provider's confirmation.
        async with service.verification_session() as session:
            await async_upsert_domain(session, "example.org", ["new.pphosted.com"], utc_now_naive())
            await session.commit()
        gateway = SmtpResult(SmtpOutcome.GATEWAY_ACCEPTED, 250, "", False, False,
                             {"provider": "Proofpoint", "gateway": True})
        monkeypatch.setattr(service, "async_verify_smtp", AsyncMock(return_value=gateway))
        changed = await service.verify_email("it@example.org")
        assert not changed.smtp_reused and changed.result == "unknown"

        # Same address checked twice should retain one pending retry. Simulate
        # another limit and a successful recheck without real network calls.
        from tasks import retry_scheduler as scheduler
        from models.models import SmtpRetryQueue
        monkeypatch.setattr(service.settings, "SMTP_CHECKS_PAUSED", False)
        monkeypatch.setattr(service.settings, "SMTP_RETRY_ENABLED", True)
        monkeypatch.setattr(service.settings, "SMTP_RETRY_MAX_ATTEMPTS", 2)
        monkeypatch.setattr(scheduler, "is_disposable", lambda _: False)
        for name in ("async_get_spf_record", "async_get_dmarc_record"):
            monkeypatch.setattr(scheduler, name, AsyncMock(return_value=None))
        limited = SmtpResult(SmtpOutcome.RECIPIENT_LIMIT, 250, "", False, False, trace)
        monkeypatch.setattr(service, "async_verify_smtp", AsyncMock(return_value=limited))
        for _ in range(2):
            result = await service.verify_email("it@example.org", force_fresh=True)
            assert result.result == "unknown" and result.score is None
            assert result.reason_code == "SMTP_RECIPIENT_LIMIT"
        query = select(SmtpRetryQueue).where(SmtpRetryQueue.email == "it@example.org")
        with SyncSessionLocal() as db:
            pending = db.scalars(query).one()
            assert pending.status == "pending" and pending.attempt == 1
        monkeypatch.setattr(scheduler, "async_verify_smtp", AsyncMock(return_value=limited))
        monkeypatch.setattr(service.settings, "SMTP_CHECKS_PAUSED", True)
        await scheduler._retry_one(pending)
        scheduler.async_verify_smtp.assert_not_awaited()
        with SyncSessionLocal() as db:
            assert db.scalars(query).one().attempt == 1
        monkeypatch.setattr(service.settings, "SMTP_CHECKS_PAUSED", False)
        await scheduler._retry_one(pending)
        with SyncSessionLocal() as db:
            second = db.scalars(query).one()
            assert second.status == "pending" and second.attempt == 2
            assert second.next_retry_at > pending.next_retry_at
        confirmed = SmtpResult(SmtpOutcome.VALID, 250, "", False, False, trace)
        monkeypatch.setattr(scheduler, "async_verify_smtp", AsyncMock(return_value=confirmed))
        await scheduler._retry_one(second)
        with SyncSessionLocal() as db:
            assert db.scalars(query).one().status == "completed"
            assert db.scalar(select(Email.verdict).where(Email.email == "it@example.org")) == "safe"
        await scheduler._persist_final_result("it@example.org", "example.org", limited, [mx], None)
        with SyncSessionLocal() as db:
            assert db.scalar(select(Email.verdict).where(Email.email == "it@example.org")) == "safe"

        # A previous lease cannot overwrite a newer timeout on the same address.
        timeout = SmtpResult(SmtpOutcome.TIMEOUT, 0, "", False, False, dict(trace, reason="timeout"))
        monkeypatch.setattr(service, "async_verify_smtp", AsyncMock(return_value=timeout))
        again = await service.verify_email("it@example.org", force_fresh=True)
        assert again.result == "unknown" and again.mail_provider == "Microsoft 365"
        await scheduler._persist_final_result("it@example.org", "example.org", confirmed, [mx], None, second.id)
        with SyncSessionLocal() as db:
            assert db.scalar(select(Email.verdict).where(Email.email == "it@example.org")) == "unknown"
            current = db.scalars(query.where(SmtpRetryQueue.status == "pending")).one()
        await scheduler._retry_one(current)
        with SyncSessionLocal() as db:
            assert db.scalar(select(Email.verdict).where(Email.email == "it@example.org")) == "safe"

        from schemas.schemas import EmailVerifyRequest
        address = EmailVerifyRequest(email="qa@xn--bcher-kva.example.net").email
        domain = address.split("@")[1]
        async with service.verification_session() as session:
            await async_upsert_email_processing(session, address, domain, job_id=None, now=utc_now_naive())
            await session.commit()
        catch = SmtpResult(SmtpOutcome.CATCH_ALL, 250, "", True, False, trace)
        monkeypatch.setattr(service, "async_verify_smtp", AsyncMock(return_value=catch))
        fresh = await service.verify_email(address, force_fresh=True)
        service.async_get_mx_records.assert_awaited_with("xn--bcher-kva.example.net")
        reused = await service.verify_email(address)
        assert reused.smtp_reused
        for check in (fresh, reused):
            assert check.result == "risky" and check.score == 70
            assert check.catch_all is True and check.smtp_valid is None
        with SyncSessionLocal() as db:
            assert db.execute(select(Email.verdict, Email.smtp_valid).where(
                Email.email.in_([address, "qa@xn--bcher-kva.example.net"]))).one() == ("risky", None)

        # EV-075: missing domain must overwrite processing under the same key.
        monkeypatch.setattr(service, "async_check_domain_exists", AsyncMock(return_value=False))
        async with service.verification_session() as session:
            await async_upsert_email_processing(session, address, domain, job_id=None, now=utc_now_naive())
            await session.commit()
        missing = await service.verify_email(address, force_fresh=True)
        assert missing.result == "unsafe" and missing.score == 0
        assert missing.reason_code == "DOMAIN_NOT_FOUND"
        with SyncSessionLocal() as db:
            assert db.execute(select(Email.verdict, Email.score).where(
                Email.email.in_([address, "qa@xn--bcher-kva.example.net"]))).one() == ("unsafe", 0)
