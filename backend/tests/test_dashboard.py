import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import dns.exception
import dns.resolver
import pytest

from api.v1.endpoints.dashboard import _csv_export, _counts
from models.models import EmailStatus
from services.dashboard_cache import cached_read, _invalidate
from validators import dns_validator as validator


def test_null_mx_does_not_fall_back_to_web_server():
    answer = SimpleNamespace(exchange=".", preference=0)
    with patch.object(validator._resolver, "resolve", return_value=[answer]) as lookup:
        assert validator.get_mx_records("example.org") == []
        lookup.assert_called_once_with("example.org", "MX")


def test_mx_timeout_is_not_recorded_as_absent():
    with patch.object(validator._resolver, "resolve", side_effect=dns.exception.Timeout), \
         patch.object(validator._retry_resolver, "resolve", side_effect=dns.exception.Timeout):
        with pytest.raises(TimeoutError):
            validator.get_mx_records("example.org")


def test_address_fallback_when_no_mx():
    with patch.object(validator._resolver, "resolve", side_effect=[dns.resolver.NoAnswer, ["192.0.2.1"]]):
        assert validator.get_mx_records("example.org") == ["example.org"]


def test_cache_coalesces_reads_and_invalidates_after_changes():
    calls = []

    @cached_read()
    async def fetch(db, days):
        calls.append(days)
        await asyncio.sleep(0)
        return days

    async def run():
        assert await asyncio.gather(*(fetch(db=object(), days=7) for _ in range(4))) == [7] * 4
        await fetch(db=None, days=30)
        _invalidate(SimpleNamespace(info={"dashboard_changed": True}))
        await fetch(db=None, days=7)
        assert calls == [7, 30, 7]

    asyncio.run(run())


def test_counts_preserve_split_status_buckets():
    result = Mock()
    result.all.return_value = [
        (EmailStatus.verified, "safe", 3, 0, 0, 0),
        (EmailStatus.verified, "risky", 1, 0, 1, 0),
        (EmailStatus.processing, "processing", 2, None, None, None),
    ]
    db = SimpleNamespace(execute=AsyncMock(return_value=result))
    total, statuses, buckets, trust, flags, flagged = asyncio.run(_counts(db))
    assert flagged == 1
    assert total == 6 and statuses["verified"] == 4
    assert buckets["safe"] == 3 and flags["role_based"] == 1 and trust == 75


def test_csv_multiple_batches_and_quoting():
    async def batches(size):
        assert size == 500
        yield ["a,b"]
        yield ["c"]

    async def run():
        cursor = SimpleNamespace(partitions=batches, close=AsyncMock())
        db = SimpleNamespace(stream=AsyncMock(return_value=cursor))
        response = await _csv_export(db, Mock(), ["item"], lambda x: {"item": x}, "out.csv", False)
        cursor.close.assert_awaited_once()
        assert response.body == b'item\r\n"a,b"\r\nc\r\n'
        large = "x" * (1024 * 1024 + 1)
        response = await _csv_export(db, Mock(), ["item"], lambda x: {"item": large + x}, "out.csv", False)
        assert "".join([part async for part in response.body_iterator]) == f'item\r\n"{large}a,b"\r\n{large}c\r\n'

    asyncio.run(run())


def test_bulk_connection_reuse_is_limited_to_persistent_loop():
    from models import database as db
    from sqlalchemy.pool import NullPool

    async def check(persistent):
        if persistent:
            db.bind_bulk_loop(asyncio.get_running_loop())
        async with db.verification_session() as session:
            pool = session.bind.pool
        if persistent:
            assert pool.size() == 1
            async with db.verification_session() as other:
                assert other.bind.pool is pool
        else:
            assert isinstance(pool, NullPool)

    try:
        asyncio.run(check(True))
        asyncio.run(check(False))
    finally:
        db.bind_bulk_loop(None)


def test_worker_loop_never_borrows_api_connections():
    from models import database as db
    async def check():
        async with db.verification_session() as session:
            return session.bind
    async def run():
        db.bind_api_loop(asyncio.get_running_loop())
        try:
            assert await check() is db.api_engine
            async def worker():
                engine = await check()
                assert await check() is engine
                return engine
            first, second = await asyncio.gather(
                asyncio.to_thread(asyncio.run, worker()), asyncio.to_thread(asyncio.run, worker()))
            assert first is not second
            assert first is not db.api_engine and second is not db.api_engine
        finally:
            db.bind_api_loop(None)
    asyncio.run(run())


def test_raw_result_marks_only_committed_domains():
    from services.dashboard_cache import _discard_changes
    from services.domain_service import _track_result
    db = SimpleNamespace(info={})
    _track_result(db, "example.test")
    assert db.info == {"dashboard_changed": True, "changed_domains": {"example.test"}}
    _discard_changes(db)
    assert not db.info


def test_status_filter_and_sort_use_indexed_verdict():
    from api.v1.endpoints.dashboard import _email_query, _email_order
    query = _email_query(None, "risky", None, False, None, None, None, None, None, None)
    statement = str(query.order_by(*_email_order("status", "desc")))
    assert "emails.verdict =" in statement
    assert "ORDER BY emails.verdict DESC, emails.created_at DESC, emails.id DESC" in statement


def test_expired_disposable_list_is_available_while_refreshing(monkeypatch):
    from validators import disposable_checker as checker
    monkeypatch.setattr(checker, "_live_domains", {"temporary.example"})
    monkeypatch.setattr(checker, "_last_fetch_time", 0)
    refresh = Mock()
    monkeypatch.setattr(checker, "_init_background", refresh)
    assert checker.is_disposable("sub.temporary.example")
    refresh.assert_called_once()


@pytest.mark.asyncio
async def test_overview_distinct_flags_and_active_job():
    from api.v1.endpoints.dashboard import dashboard_overview
    job = {"job_id":"demo", "file_name":"demo.csv", "processed":3, "total":4}
    result = Mock()
    result.mappings.return_value.first.return_value = job
    db = SimpleNamespace(execute=AsyncMock(return_value=result))
    with patch("api.v1.endpoints.dashboard._counts", new=AsyncMock(
        return_value=(4, {}, {"safe":4}, 100, {"disposable":1, "role_based":1}, 1)
    )):
        data = await dashboard_overview(db)
    assert data["flagged"] == 1
    assert data["active_job"]["job_id"] == "demo"
