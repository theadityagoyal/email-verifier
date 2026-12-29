from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
import pytest_asyncio
import os
import httpx
from uuid import uuid4
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.dialects.mysql import dialect

from api.v1.endpoints.insights import comparison, normalize_target
from models.models import Email, JobResult, DeliveryFeedback
from models.operations import Suppression, Activity, Subscription
from models.tenant import WorkspaceSession, organization_scope
from services.controls import automatic_block, debit, export_policy, lock_plan
from tasks.workspace_automation import destination
from utils.timezone import utc_now_naive


@pytest.fixture
def engine():
    engine = create_engine("sqlite://")
    for model in [Email, JobResult, Suppression, DeliveryFeedback, Subscription, Activity]:
        model.__table__.create(engine)
    yield engine
    engine.dispose()


def test_debit_limits():
    plan = SimpleNamespace(active=True, credits=None, expires_at=None)
    debit(plan, 100)
    assert plan.credits is None
    plan.credits = 3
    debit(plan, 2)
    assert plan.credits == 1
    for active, expiry, units in [(True, None, 2), (False, None, 1), (True, utc_now_naive()-timedelta(days=1), 1)]:
        plan.active, plan.expires_at = active, expiry
        with pytest.raises(HTTPException) as err:
            debit(plan, units)
        assert err.value.status_code == 402 and plan.credits == 1


def test_suppression_normalization():
    assert normalize_target(" A@Example.ORG ") == "a@example.org"
    assert normalize_target("Example.ORG") == "example.org"
    with pytest.raises(HTTPException):
        normalize_target("wrong@@example.org")


def test_export_suppression_and_workspace_isolation(engine):
    for org in [1, 2]:
        with organization_scope(org), WorkspaceSession(engine) as db:
            for index, address in enumerate(["ok@example.org", "stop@example.org", "me@blocked.org",
                                             "bad@example.org", "role@example.org", "user@gmail.com"]):
                db.add(Email(id=org*10+index, email=address, domain=address.split("@")[1],
                             status="verified", role_based=index==4))
            if org == 1:
                db.add(Suppression(target="stop@example.org", reason="unsubscribe"))
                db.add(Suppression(target="blocked.org", reason="manual"))
                db.add(DeliveryFeedback(id=4, email_id=13, checked_at=utc_now_naive(),
                       recorded_at=utc_now_naive(), provider="Demo", verdict="safe", outcome="complaint"))
            db.commit()
            def addresses(preset=None, status=None):
                return set(db.scalars(export_policy(select(Email.email), status, preset)))
            assert len(addresses()) == 6
            assert len(addresses(status="safe")) == (3 if org == 1 else 6)
            if org == 1:
                assert addresses("safe") == addresses(status="safe")
                with pytest.raises(HTTPException):
                    addresses("suppressed", "safe")
                assert addresses("marketing") == {"ok@example.org", "user@gmail.com"}
                assert addresses("public") == {"user@gmail.com"}
                assert addresses("suppressed") == {"bad@example.org","stop@example.org","me@blocked.org"}
            else:
                assert not addresses("suppressed")


@pytest.mark.asyncio
async def test_presets_filter_list_and_counts_like_export(engine):
    from api.v1.endpoints.email_reports import email_rows, email_insights
    from services.controls import PRESETS
    with organization_scope(991), WorkspaceSession(engine) as session:
        for index, (address, status) in enumerate([
            ("ok@example.org", "verified"), ("team@example.org", "verified"),
            ("stop@example.org", "verified"), ("test@gmail.com", "verified"),
            ("bad@example.org", "invalid"), ("waiting@example.org", "uncertain"),
        ]):
            session.add(Email(id=index+1, email=address, domain=address.split("@")[1],
                              status=status, role_based=index==1, syntax_valid=True))
        session.commit()
        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute),
                             scalars=AsyncMock(side_effect=session.scalars))
        args = dict(db=db, score_min=None, score_max=None)
        before = await email_insights(preset="marketing", **args)
        assert before["counts"]["safe"] == 3
        session.add(Suppression(target="stop@example.org", reason="unsubscribe"))
        session.commit()
        for preset in sorted(PRESETS):
            expected = set(session.scalars(export_policy(select(Email.email), None, preset)))
            rows = await email_rows(preset=preset, page=1, size=20, **args)
            summary = await email_insights(preset=preset, **args)
            assert {row.email for row in rows} == expected, preset
            assert sum(summary["counts"].values()) == len(expected), preset
        assert not await email_rows(preset="marketing", domain="absent.org", page=1, size=20, **args)


def test_quality_snapshot_after_address_deletion(engine):
    from services.list_quality import quality_query
    with organization_scope(1), WorkspaceSession(engine) as db:
        db.add(Suppression(target="gamil.com", reason="manual"))
        db.add(Suppression(target="one@gamil.com", reason="hard_bounce"))
        db.add(JobResult(job_id="q", email="one@gamil.com", bucket="unknown",
                         payload={"disposable": True, "reason_code": "SMTP_RATE_LIMITED"}))
        db.commit()
        row = db.execute(quality_query("q")).one()
        assert row.suppressed == row.hard_bounces == row.typos == row.disposable == row.limited == 1
    with organization_scope(2), WorkspaceSession(engine) as db:
        assert not db.execute(quality_query("q")).all()


def test_legacy_quality_and_mixed_comparison(engine):
    from services.list_quality import quality_query
    scope = Email.job_id == "old"
    with organization_scope(1), WorkspaceSession(engine) as db:
        db.add(Email(id=7, job_id="old", email="a@example.org", domain="example.org",
                     status="verified", reason_code="SMTP_RATE_LIMITED"))
        db.add(JobResult(job_id="new", email="a@example.org", bucket="unsafe", payload={}))
        db.add(Suppression(target="example.org", reason="manual"))
        db.commit()
        row = db.execute(quality_query("old", scope)).one()
        assert row.bucket == "safe" and row.limited == row.suppressed == 1
        assert db.execute(comparison("old", "new", (scope, None))).one().change == "changed"
    with organization_scope(2), WorkspaceSession(engine) as db:
        assert not db.execute(quality_query("old", scope)).all()
        assert not db.execute(comparison("old", "new", (scope, None))).all()


def test_log_privacy():
    import logging
    from utils.logging import PrivateFormatter
    message = "GET /emails?address=hidden%%40demo.test&search=secret HTTP/1.1 %s other%%40demo.org"
    record = logging.LogRecord("example", 20, "", 1, message, ("test@example.org",), None)
    line = PrivateFormatter().format(record)
    assert "secret" not in line and "@" not in line and "%40" not in line
    assert "GET /emails" in line


def test_snapshot_differences(engine):
    with organization_scope(1), WorkspaceSession(engine) as db:
        for job, entries in [("a",["same","changed","old"]), ("b",["same","changed","new"])]:
            for name in entries:
                db.add(JobResult(job_id=job, email=name+"@example.org", payload={},
                                 bucket="unsafe" if job=="b" and name=="changed" else "safe"))
        db.commit()
        result = {row.email.split("@")[0]:row.change for row in db.execute(comparison("a","b"))}
        assert result == {"same":"unchanged","changed":"changed","old":"removed","new":"added"}
    with organization_scope(2), WorkspaceSession(engine) as db:
        assert not db.execute(comparison("a","b")).all()


@pytest.mark.asyncio
async def test_mysql_plan_lock_and_automatic_insert():
    with organization_scope(42):
        db = AsyncMock()
        await lock_plan(db)
        assert "FOR UPDATE" in str(db.scalar.await_args.args[0].compile(dialect=dialect()))
        for stmt in [db.execute.await_args.args[0],automatic_block("a@example.org","hard_bounce")]:
            compiled = stmt.compile(dialect=dialect())
            assert compiled.params["organization_id"] == 42
            assert "ON DUPLICATE KEY UPDATE" in str(compiled)


def test_webhook_config_is_per_workspace(monkeypatch):
    from utils.config import settings
    monkeypatch.setattr(settings, "WORKSPACE_WEBHOOKS", {
        "1":{"url":"https://example.org/receive","secret":"a"*32},
        "2":{"url":"http://example.org","secret":"a"*32}})
    for org in [1,2,3]:
        with organization_scope(org):
            assert bool(destination()) == (org==1)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider,payload", [
    ("hubspot", {"results":[{"id":"1","properties":{"email":"a@example.org"}}]}),
    ("salesforce", {"records":[{"Id":"1","Email":"a@example.org"}]}),
    ("mailchimp", {"members":[{"id":"1","email_address":"a@example.org"}],"total_items":1}),
    ("zoho", {"data":[{"id":"1","Email":"a@example.org"}],"info":{}}),
])
async def test_contact_connectors(provider, payload):
    from services.contact_import import contact_page
    def respond(request):
        assert request.method == "GET" and request.url.scheme == "https"
        assert "authorization" in request.headers
        return httpx.Response(200, json=payload)
    config = dict(token="test", region="us1" if provider=="mailchimp" else "com",
                  audience="abcd", host="test.my.salesforce.com")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        assert await contact_page(client, provider, config, "") == ([dict(id="1", email="a@example.org")], None)


@pytest_asyncio.fixture
async def isolated_pool():
    from models.database import api_engine
    await api_engine.dispose(close=False)
    try:
        yield
    finally:
        await api_engine.dispose()


@pytest.mark.skipif(os.getenv("TEST_TENANTS") != "1", reason="Disposable MySQL required")
@pytest.mark.asyncio
async def test_workspace_controls_end_to_end(monkeypatch, isolated_pool):
    from main import app
    from models.database import ApiSession
    from models.models import Job, JobStatus
    from utils.config import settings
    from services.controls import charge
    slug = "ops"+uuid4().hex[:10]
    email = "owner@example.org"
    key = str(uuid4())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test/api/v1/") as client:
        signup = await client.post("auth/signup", json=dict(email=email, password="integration-test-only",
                                                           organization=slug, name="Quality"))
        owner = signup.json()
        client.headers["Authorization"] = "Bearer "+owner["token"]
        with organization_scope(owner["organization_id"]):
            async with ApiSession() as db:
                db.add(Job(job_id=key, file_name="list.csv", status=JobStatus.completed))
                await db.flush()
                db.add(JobResult(job_id=key,email=email,bucket="safe",payload={}))
                db.add(Email(email=email,domain="example.org",status="verified",smtp_diagnostics={"provider":"Google"}))
                await db.commit()
        assert (await client.get("tools/providers")).json()[0]["provider"]=="Google"
        assert (await client.get("tools/benchmark")).json()["comparable"] == 0
        assert (await client.get("tools/operations")).status_code == 403
        assert (await client.get("tools/quality",params={"job_id":key})).json()["safe_share"]==100
        assert email in (await client.get("emails/export?status=safe")).text
        block = (await client.post("tools/suppressions",json=dict(target="example.org",reason="manual"))).json()
        from services.controls import suppressed_count, automatic_block
        with organization_scope(owner["organization_id"]):
            async with ApiSession() as db:
                assert await suppressed_count(db,[email, "a@other.org"]) == 1
                await db.execute(automatic_block(email,"hard_bounce"))
                assert await suppressed_count(db,[email]) == 1
                await db.rollback()
        assert email not in (await client.get("emails/export?status=safe")).text
        assert email not in (await client.get("emails/export?preset=safe")).text
        quality = (await client.get("tools/quality", params={"job_id":key})).json()
        assert quality["quality_score"] == 0 and quality["suppressed"] == 1
        assert (await client.delete("tools/suppressions/"+str(block["id"]))).is_success
        plan=dict(organization=slug, name="Demo", active=True, expires_at=None, unlimited=False, add_credits=3)
        assert (await client.post("tools/plan",json=plan)).status_code == 403
        monkeypatch.setattr(settings,"PLATFORM_ADMINS",[(slug,email)])
        assert (await client.get("tools/operations")).json()["report_limit"] > 0
        assert (await client.post("tools/plan",json=plan)).json()["credits"]==3
        with organization_scope(owner["organization_id"]):
            async with ApiSession() as db:
                await charge(db, "Test", "upload.accepted", 3)
                await db.commit()
        assert (await client.post("verify-email",json=dict(email=email))).status_code == 402
        assert (await client.get("tools/management")).json()["credits"]==0
        assert (await client.post("tools/automation",json={"days":90,"webhook":False})).is_success
        assert (await client.post("tools/automation",json={"webhook":False})).is_success
        assert (await client.get("tools/management")).json()["days"] == 90
        assert (await client.get("tools/activity")).json()["items"][0]["action"]=="automation.updated"
        from tasks.workspace_automation import digest, recheck
        from tasks import workspace_automation as worker
        from models.models import Notification
        from sqlalchemy import update
        from unittest.mock import Mock
        await client.post("tools/plan", json=plan)
        monkeypatch.setattr(settings, "SMTP_CHECKS_PAUSED", False)
        verify = AsyncMock(return_value=SimpleNamespace(result="unsafe"))
        monkeypatch.setattr(worker, "verify_email", verify)
        with organization_scope(owner["organization_id"]):
            async with ApiSession() as db:
                await db.execute(update(Email).where(Email.email==email).values(
                    verified_at=utc_now_naive()-timedelta(days=100)))
                await db.commit()
            await digest()
            await digest()
            await recheck()
            verify.assert_awaited_once_with(email,force_fresh=True)
            async with ApiSession() as db:
                assert len((await db.scalars(select(Activity).where(Activity.action=="quality.weekly"))).all()) == 1
                assert await db.scalar(select(Subscription.credits)) == 2
                assert await db.scalar(select(Notification.id).where(Notification.message==email))
            monkeypatch.setattr(settings,"WORKSPACE_WEBHOOKS",{str(owner["organization_id"]):{
                "secret":"a"*32,"url":"https://example.org/webhook"}})
            assert (await client.post("tools/automation",json={"days":90,"webhook":True})).is_success
            def receive(request):
                assert request.headers["X-Event-Signature"]
                assert b"automation.updated" in request.content
                assert email.encode() not in request.content
                return httpx.Response(200)
            called = Mock(side_effect=receive)
            factory = httpx.AsyncClient
            monkeypatch.setattr(worker.httpx,"AsyncClient",lambda **kw:factory(transport=httpx.MockTransport(called),**kw))
            await worker.dispatch()
            await worker.dispatch()
            assert called.call_count==1
