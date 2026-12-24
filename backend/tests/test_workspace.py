import os
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select
from fastapi.testclient import TestClient

from main import app
from models.database import ApiSession, api_engine, SyncSessionLocal
from models.models import Email, Job, JobStatus
from models.tenant import organization_scope
from services.domain_service import async_upsert_email_processing, async_upsert_domain
from utils.timezone import utc_now_naive


def test_dashboard_requires_session():
    client = TestClient(app)
    for path in ["config/status-mapping", "admin/api-keys", "dashboard/overview", "notifications", "auth/members"]:
        assert client.get("/api/v1/" + path).status_code == 401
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
        await call("GET", "auth/members", user, 403)
        assert len((await call("GET", "auth/members", b)).json()) == 1
        key = (await call("POST", "admin/api-keys", a, 201, json={"name": "private"})).json()
        assert (await call("GET", "admin/api-keys", b)).json() == []
        await call("POST", "admin/api-keys/" + key["prefix"] + "/revoke", b, 404)
        await call("DELETE", "notifications/clear-all", b)
        assert (await call("GET", "notifications", a)).json()["total"] == 1
        assert (await call("GET", "notifications", b)).json()["total"] == 0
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
                if n == 1:
                    assert "private.org" not in res.text and "secret.csv" not in res.text
        await call("GET", "jobs/" + job, b, 404)
        await call("DELETE", "jobs/" + job, b, 404)
        await call("DELETE", "emails/test@private.org", b, 404)
        url = "http://test/api/external/v1/jobs/" + job
        assert (await client.get(url, headers={"X-API-Key": key["api_key"]})).status_code == 200
        other = (await call("POST", "admin/api-keys", b, 201, json={"name": "other"})).json()
        assert (await client.get(url, headers={"X-API-Key": other["api_key"]})).status_code == 404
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

    mx = "tenant.mail.protection.outlook.com"
    monkeypatch.setattr(service, "is_disposable", lambda _: False)
    for name, value in (("async_check_domain_exists", True), ("async_get_mx_records", [mx]),
                        ("async_get_spf_record", None), ("async_get_dmarc_record", None)):
        monkeypatch.setattr(service, name, AsyncMock(return_value=value))
    with organization_scope(a["organization_id"]):
        for outcome, expected in [(SmtpOutcome.UNKNOWN, "unknown"), (SmtpOutcome.VALID, "safe")]:
            trace = {"provider": "Microsoft 365", "version": 2, "replies": [{"stage": "target", "code": 250}]}
            smtp = SmtpResult(outcome, 250, "", False, False, trace)
            monkeypatch.setattr(service, "async_verify_smtp", AsyncMock(return_value=smtp))
            result = await service.verify_email("it@example.org", force_fresh=True)
            assert result.result == expected
            with SyncSessionLocal() as db:
                row = db.execute(select(Email.verdict, Email.score, Email.smtp_diagnostics)
                                 .where(Email.email == "it@example.org")).one()
                assert row == (expected, None if expected == "unknown" else 100, trace)
