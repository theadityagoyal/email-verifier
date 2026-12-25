import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from api.v1.endpoints import auth
from scripts import manage_api_keys as cli
from utils import rate_limiter


@pytest.mark.asyncio
async def test_client_ip(monkeypatch):
    monkeypatch.setattr(auth.settings, "AUTH_PROXY_HOST", "frontend")
    lookup = AsyncMock(return_value=[(None, None, None, None, ("172.18.0.3", 0))])
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", lookup)

    def request(ip, peer="172.18.0.3"):
        return Request(dict(type="http", client=(peer, 123), headers=[(b"x-real-ip", ip.encode())]))

    for ip in ("192.0.2.1", "192.0.2.2"):
        assert await auth.client_ip(request(ip)) == ip
    assert await auth.client_ip(request("192.0.2.1", "192.0.2.5")) == "192.0.2.5"
    assert await auth.client_ip(request("invalid")) == "172.18.0.3"
    lookup.side_effect = OSError()
    assert await auth.client_ip(request("192.0.2.1")) == "172.18.0.3"


def test_idle_eviction(monkeypatch):
    now = 0
    monkeypatch.setattr(rate_limiter, "time", SimpleNamespace(monotonic=lambda: now))
    limiter = rate_limiter.RateLimiter()
    assert limiter.check("ip", 1, 60)[0]
    assert limiter.check("reset:1", 1, 900)[0]
    now = 60
    assert limiter.check("new", 1, 60)[0]
    assert "ip" not in limiter._buckets and "ip" not in limiter._expires
    assert limiter.check("reset:1", 1, 900) == (False, 840)
    now = 900
    assert limiter.check("reset:1", 1, 900)[0]
    assert not limiter.check("invalid", 0, 60)[0]


@pytest.mark.parametrize("flag", ["--rate-limit", "--bulk-limit"])
@pytest.mark.parametrize("value", ["0", "-1"])
def test_invalid_quota_rejected_before_db(monkeypatch, flag, value):
    monkeypatch.setattr(sys, "argv", ["cli", "--organization", "north", "create", "--name", "test", flag, value])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
