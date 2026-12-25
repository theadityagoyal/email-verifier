from collections import OrderedDict
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from api.v1.endpoints import admin
from models.tenant import organization_scope, current_org
from services import domain_report as reports, dashboard_cache as cache
from utils.config import settings


@pytest.mark.asyncio
async def test_scoped_invalidation_and_eviction(monkeypatch):
    monkeypatch.setattr(reports, "_snapshots", OrderedDict())
    monkeypatch.setattr(reports, "_MAX_SNAPSHOTS", 2)
    reads, fetches = [], []

    @cache.cached_read()
    async def read(db):
        reads.append(current_org.get())
        return current_org.get()

    async def fetch(names):
        fetches.append((current_org.get(), names))
        return {"example.org": current_org.get()}

    async def check(org):
        with organization_scope(org):
            assert await read(db=None) == org
            assert (await reports.snapshot(fetch))["example.org"] == org

    for org in (1, 2, 1):
        await check(org)
    session = NS(info=dict(organization_id=1, changed_domains={"example.org"}, dashboard_changed=True))
    with organization_scope(2):
        reports.committed(session)
        cache._invalidate(session)
    await check(2)
    await check(1)
    assert reads == [1, 2, 1]
    assert fetches == [(1, None), (2, None), (1, {"example.org"})]
    await check(3)
    assert list(reports._snapshots) == [1, 3]
    await check(2)
    assert fetches[-1] == (2, None)


@pytest.mark.asyncio
async def test_provider_signals_only_for_operators(monkeypatch):
    monkeypatch.setattr(settings, "PLATFORM_ADMINS", [("north", "OWNER@example.org")])
    monkeypatch.setattr(settings, "SES_ORGANIZATION_ID", 2)
    monkeypatch.setattr("services.smtp_health.identity_health", lambda: {"forward":"public"})
    provider = Mock(return_value=[{"blocked": 5}])
    monkeypatch.setattr("validators.smtp_policy.provider_health", provider)
    profile = dict(email="owner@example.org", role="admin", organization="south")
    with organization_scope(2):
        result = await admin.smtp_health(profile)
        assert result["providers"] is None and "ses" in result
        provider.assert_not_called()
    with organization_scope(1):
        result = await admin.smtp_health(dict(profile, organization="north"))
        assert result["providers"] == [{"blocked": 5}] and "ses" not in result


@pytest.mark.asyncio
async def test_slow_domain_refresh_does_not_block_other_workspaces(monkeypatch):
    import asyncio
    monkeypatch.setattr(reports, "_snapshots", OrderedDict())
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(_):
        started.set()
        await release.wait()
        return {"slow": 1}

    async def fast(_):
        return {"fast": 2}

    with organization_scope(2):
        assert await reports.snapshot(fast) == {"fast": 2}
    with organization_scope(1):
        pending = asyncio.create_task(reports.snapshot(slow))
        await started.wait()
        same = asyncio.create_task(reports.snapshot(fast))
    try:
        with organization_scope(2):
            assert await asyncio.wait_for(reports.snapshot(slow), 1) == {"fast": 2}
        assert not same.done()
    finally:
        release.set()
        assert await pending == await same == {"slow": 1}
