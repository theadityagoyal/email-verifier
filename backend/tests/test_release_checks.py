import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import create_engine

from models.models import Email, DeliveryFeedback
from models.tenant import WorkspaceSession, organization_scope
from services import crm_sync
from services.benchmark import benchmark
from services.monitoring import CapacityMiddleware, monitor
from utils.timezone import utc_now_naive
from validators.smtp_policy import needs_retry


def test_deferred_not_rejected():
    trace = {"reason": "provider_paused", "stage": "queue", "remaining_seconds": 600, "replies": []}
    assert needs_retry("blocked", trace)
    assert not needs_retry("blocked", dict(trace, policy_detail="spamhaus"))
    assert not needs_retry("blocked", dict(trace, replies=[{"code": 550}]))
    assert not needs_retry("blocked", dict(trace, reason="checks_paused"))


@pytest.mark.asyncio
async def test_grouped_outcomes_and_tenant_isolation():
    engine = create_engine("sqlite://")
    for model in (Email, DeliveryFeedback):
        model.__table__.create(engine)
    with organization_scope(1), WorkspaceSession(engine) as db:
        now = utc_now_naive()
        for i, provider in enumerate(["Microsoft 365", "Outlook.com", "Google Workspace"], 1):
            db.add(Email(id=i, email=f"{i}@example.org", status="uncertain", verified_at=now,
                         smtp_diagnostics={"provider":provider, "reason":"provider_paused"}))
            db.add(DeliveryFeedback(id=i, email_id=i, checked_at=now, recorded_at=now,
                provider=provider, verdict="safe", outcome="delivered" if i==1 else "hard_bounce"))
        db.commit()
        data = await benchmark(AsyncMock(execute=AsyncMock(side_effect=db.execute)))
        assert data["providers"]["Microsoft"]["paused"] == 2
        assert data["providers"]["Google"]["unknown_pct"] == 100
        assert data["providers"]["Yahoo"]["unknown_pct"] is None
        assert data["agreement_pct"] == 33.33 and data["safe_bounce_pct"] == 66.67
    with organization_scope(2), WorkspaceSession(engine) as db:
        data = await benchmark(AsyncMock(execute=AsyncMock(side_effect=db.execute)))
        assert data["agreement_pct"] is None and not data["comparable"]
    engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["hubspot", "salesforce", "zoho", "mailchimp"])
async def test_crm_sync_mock_only(monkeypatch, provider):
    seen = []
    def respond(req):
        seen.append(req.method)
        if req.method == "POST":
            if provider == "hubspot":
                assert req.url.host == "api.hubspot.com"
            assert b"grant_type=refresh_token" in req.content
            return httpx.Response(200, json={"access_token":"renewed"})
        assert crm_sync.FIELDS[provider].encode() in req.content
        assert b"unsafe" in req.content and b"example.org" not in req.content
        assert req.headers["authorization"].endswith("renewed")
        return httpx.Response(200, json={"data":[{"status":"success"}]})
    cfg = dict(sync="preview", client_id="mock", client_secret="mock", refresh_token="mock",
               host="demo.my.salesforce.com", region="com", audience="demo")
    if provider == "mailchimp":
        cfg.pop("refresh_token")
        cfg.update(token="renewed", region="us1")
    monkeypatch.setattr(crm_sync, "contact_page", AsyncMock(return_value=([{"email":"x@example.org","id":"123"}],"next")))
    monkeypatch.setattr(crm_sync, "resolve", AsyncMock(return_value="unsafe"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        cursor, detail = await crm_sync.sync_page(client, provider, cfg, "")
        assert cursor == "next" and "updated 0" in detail and not set(seen)-{"POST"}
        _, detail = await crm_sync.sync_page(client, provider, dict(cfg,sync="write"), cursor)
        assert "updated 1" in detail
        assert seen[-1] == ("PUT" if provider == "zoho" else "PATCH")
        crm_sync.contact_page.return_value = ([{"email":"x@example.org", "id":"123", "previous":"unsafe"}], None)
        _, detail = await crm_sync.sync_page(client, provider, dict(cfg,sync="write"), cursor)
        assert "updated 0" in detail
        with pytest.raises(ValueError):
            await crm_sync.sync_page(client, provider, dict(cfg,sync="off"), cursor)


@pytest.mark.asyncio
async def test_capacity_cleanup_and_overload(monkeypatch):
    from utils.config import settings
    monkeypatch.setattr(monitor, "slots", asyncio.Semaphore(1))
    monkeypatch.setattr(settings, "REPORT_WAIT_SECONDS", 0.01)
    async def fail(*args):
        raise RuntimeError("fixture")
    app = CapacityMiddleware(fail)
    scope = {"type":"http","method":"GET","path":"/api/v1/tools/quality"}
    with pytest.raises(RuntimeError):
        await app(scope, None, None)
    assert monitor.running == monitor.active == 0
    async with monitor.slots:
        send = AsyncMock()
        await app(scope, None, send)
        assert send.await_args_list[0].args[0]["status"] == 503
    assert monitor.waiting == 0
