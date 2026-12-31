from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from api.external.v1 import dependencies as deps
from api.external.v1.endpoints import bulk
from utils.rate_limiter import RateLimiter


@pytest.mark.asyncio
async def test_independent_job_quotas_and_revocation(monkeypatch):
    key = NS(id=1, is_active=True)
    used, log = AsyncMock(), AsyncMock()
    monkeypatch.setattr(deps, "_get_api_key_from_db", AsyncMock(return_value=key))
    monkeypatch.setattr(deps, "_update_last_used", used)
    monkeypatch.setattr(deps, "log_api_usage", log)
    monkeypatch.setattr(deps, "job_limiter", RateLimiter())
    monkeypatch.setattr(deps.settings, "API_JOB_STATUS_PER_MIN", 1)
    monkeypatch.setattr(deps.settings, "API_JOB_EXPORT_PER_MIN", 1)
    app = FastAPI()
    app.include_router(bulk.router)
    app.dependency_overrides[bulk.get_db] = lambda: NS(
        execute=AsyncMock(return_value=NS(scalar_one_or_none=lambda: None)))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test", headers={"X-API-Key":"test"}) as client:
        for path, name in [("/jobs/bulk", "job_status"), ("/jobs/bulk/export", "job_export")]:
            assert (await client.get(path)).status_code == 404
            log.assert_awaited_with(1, name, 404)
            denied = await client.get(path)
            assert denied.status_code == 429 and int(denied.headers["Retry-After"]) > 0
            log.assert_awaited_with(1, name, 429)
            key.is_active = False
            assert (await client.get(path)).status_code == 401
            log.assert_awaited_with(1, name, 401)
            key.is_active = True
        assert used.await_count == 2
        key.id = 2
        assert (await client.get("/jobs/bulk")).status_code == 404
        used.assert_awaited_with(2)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["verify", "bulk"])
async def test_last_used_only_after_quota(operation, monkeypatch):
    key = NS(id=7, rate_limit_per_min=1, bulk_limit_per_hour=1)
    used = AsyncMock()
    monkeypatch.setattr(deps, "_update_last_used", used)
    monkeypatch.setattr(deps, "log_api_usage", AsyncMock())
    monkeypatch.setattr(deps, operation + "_rate_limiter", RateLimiter())
    check = getattr(deps, "rate_limit_" + operation)
    assert await check(None, key) is key
    with pytest.raises(deps.HTTPException) as exc:
        await check(None, key)
    assert exc.value.status_code == 429
    used.assert_awaited_once_with(7)
