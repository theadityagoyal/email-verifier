from unittest.mock import AsyncMock, Mock

import dns.resolver
import pytest

from services import email_service as service
from validators import dns_validator as checks


@pytest.mark.parametrize("stage", ["domain", "mx"])
@pytest.mark.asyncio
async def test_dns_failure_is_not_invalid(monkeypatch, stage):
    monkeypatch.setattr(service, "is_disposable", lambda _: False)
    monkeypatch.setattr(service, "_persist_result", AsyncMock())
    monkeypatch.setattr(service, "async_check_domain_exists", AsyncMock(return_value=True))
    monkeypatch.setattr(service, "async_verify_smtp", AsyncMock())
    method = "async_get_mx_records" if stage == "mx" else "async_check_domain_exists"
    monkeypatch.setattr(service, method, AsyncMock(side_effect=checks.LookupUnavailable()))
    result = await service.verify_email("it@example.org", force_fresh=True)
    assert result.result == "unknown" and result.score is None
    assert result.reason_code == "DNS_UNAVAILABLE" and result.verified_at
    assert result.domain_exists is (True if stage == "mx" else None)
    assert result.dns_checked_at is None and result.mx_found is None
    service.async_verify_smtp.assert_not_called()


@pytest.mark.parametrize("err", [dns.resolver.NoNameservers, dns.exception.Timeout])
def test_unavailable_resolver(monkeypatch, err):
    for obj in [checks._resolver, checks._retry_resolver]:
        monkeypatch.setattr(obj, "resolve", Mock(side_effect=err()))
    with pytest.raises(checks.LookupUnavailable):
        checks.check_domain_exists("example.org")
    with pytest.raises(checks.LookupUnavailable):
        checks.get_mx_records("example.org")


def test_domain_absent_is_definitive(monkeypatch):
    monkeypatch.setattr(checks._resolver, "resolve", Mock(side_effect=dns.resolver.NXDOMAIN()))
    assert checks.check_domain_exists("absent.example.org") is False


@pytest.mark.asyncio
async def test_same_address_independent_tenants_and_cancelled_waiter():
    import asyncio
    from models.tenant import organization_scope
    from utils.verification_lock import EmailLockManager

    locks = EmailLockManager()
    address = "sales@example.org"
    with organization_scope(1):
        holder = await locks.acquire(address)
        waiter = asyncio.create_task(locks.acquire(address))
        await asyncio.sleep(0.02)
        assert not waiter.done()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        with organization_scope(2):
            other = await asyncio.wait_for(locks.acquire(address), 1)
            await locks.release(address, other)
        await locks.release(address, holder)
        next_holder = await asyncio.wait_for(locks.acquire(address), 1)
        await locks.release(address, next_holder)
    assert locks.active_lock_count() == 0


@pytest.mark.asyncio
async def test_duplicate_waiters_finish_in_same_workspace():
    import asyncio
    from utils.verification_lock import EmailLockManager
    locks = EmailLockManager()
    active = 0

    async def check():
        nonlocal active
        holder = await locks.acquire("a@example.org")
        try:
            active += 1
            await asyncio.sleep(0.001)
            assert active == 1
            active -= 1
        finally:
            await locks.release("a@example.org", holder)

    await asyncio.wait_for(asyncio.gather(*(check() for _ in range(6))), 3)
    assert locks.active_lock_count() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [1205, 1213, 9999])
async def test_queue_retries_only_lock_failures(code):
    from sqlalchemy.exc import OperationalError
    from tasks.retry_scheduler import _update_queue_entry
    session = AsyncMock()
    error = OperationalError("update", {}, Exception(code, "database failure"))
    session.execute.side_effect = [error, None]
    if code == 9999:
        with pytest.raises(OperationalError):
            await _update_queue_entry(session, 5, 2, None, "pending")
        session.commit.assert_not_called()
    else:
        await _update_queue_entry(session, 5, 2, None, "pending")
        assert session.execute.await_count == 2
        session.commit.assert_awaited_once()
    session.rollback.assert_awaited_once()
