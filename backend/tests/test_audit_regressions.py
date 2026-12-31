"""Regression cases for billing, delivery policy, uploads and concurrent recovery."""
import asyncio
import os
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from api.external.v1.endpoints import verify as external
from api.v1.endpoints import verify as internal
from models.tenant import organization_scope
from services import bulk_dns, controls


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/verify", "/verify-email"])
@pytest.mark.parametrize("value", ["", "  ", "\t"])
async def test_rejected_verification_never_charged(monkeypatch, path, value):
    app = FastAPI()
    app.include_router(internal.router)
    app.include_router(external.router)
    app.dependency_overrides[internal.require_session] = lambda: "test"
    app.dependency_overrides[external.rate_limit_verify] = lambda: NS(id=1)
    charge = AsyncMock()
    monkeypatch.setattr(controls, "single_charge", charge)
    monkeypatch.setattr(internal, "single_charge", charge)
    monkeypatch.setattr(internal, "sessions", {"test": ({"email": "test@example.org"},)})
    monkeypatch.setattr(external, "log_api_usage", AsyncMock())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post(path, json={"email": value})).status_code == 400
    charge.assert_not_awaited()


@pytest.mark.asyncio
async def test_invalidation_during_shared_dns_lookup():
    gate = asyncio.Event()
    answer = bulk_dns.DnsRecords(True, ("mx.example.org",), True, True, None)

    async def fetch(domain):
        await gate.wait()
        return answer

    with organization_scope(75):
        tasks = [asyncio.create_task(bulk_dns.lookup("audit", "example.org", fetch)) for _ in range(2)]
        await asyncio.sleep(0)
        bulk_dns.invalidate(domains={"example.org"})
        gate.set()
        assert await asyncio.gather(*tasks) == [(answer, False), (answer, True)]
        assert (75, "audit", "example.org") not in bulk_dns._answers


@pytest.mark.asyncio
async def test_suppression_independent_of_feedback_window():
    from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
    from models.models import DeliveryFeedback, Email
    from models.operations import Suppression
    from models.tenant import WorkspaceSession
    from services.email_service import _needs_delivery_context
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            for table in (DeliveryFeedback.__table__, Suppression.__table__):
                await conn.run_sync(table.create)
        async with AsyncSession(engine, sync_session_class=WorkspaceSession) as session:
            result = Email(email="audit@example.org", domain="example.org")
            with organization_scope(75):
                assert not await _needs_delivery_context(session, result)
                session.add(Suppression(id=1, target="example.org", reason="manual"))
                await session.commit()
                assert await _needs_delivery_context(session, result)
        async with AsyncSession(engine, sync_session_class=WorkspaceSession) as session:
            with organization_scope(76):
                assert not await _needs_delivery_context(session, result)
    finally:
        await engine.dispose()


def test_csv_export_names_and_formula_safety():
    import csv
    import io
    from api.v1.endpoints.bulk import _scored_csv, _sheet_rows
    from services.csv_export import csv_attachment, safe_record

    assert 'filename="contacts.csv"' in csv_attachment("contacts.xlsx")
    header = csv_attachment("verified_名单.xls")
    assert header.isascii() and "filename*=UTF-8''verified_" in header and header.endswith(".csv")
    assert safe_record({"a": " +123", "b": -1}) == {"a": "' +123", "b": -1}
    sheet = _sheet_rows(b"Email,=header\na@example.org,  @name\n", "list.csv")
    result = "".join(_scored_csv(sheet, {"a@example.org": (91, "safe")}, "all"))
    assert list(csv.reader(io.StringIO(result))) == [
        ["Email", "'=header", "Score", "Status"], ["a@example.org", "'  @name", "91", "Safe"]
    ]


def test_coordinator_unique_per_workspace_and_released_on_failure():
    from services.job_activity import coordinate_once, coordinating

    @coordinate_once
    def run(job_id):
        assert coordinating(job_id)
        assert run(job_id) is None
        with organization_scope(89):
            assert not coordinating(job_id)
        raise RuntimeError("interruption")

    with organization_scope(88):
        with pytest.raises(RuntimeError, match="interruption"):
            run("one")
        assert not coordinating("one")


def test_watchdog_ignores_lost_transition(monkeypatch):
    from unittest.mock import Mock
    from tasks import job_watchdog as watchdog
    job = NS(job_id="one", processed=1, total=3, started_at=None, cancel_requested=False)
    db = Mock()
    db.execute.side_effect = [Mock(scalars=lambda: NS(all=lambda: [job])), NS(rowcount=0)]
    notify = Mock()
    monkeypatch.setattr(watchdog, "SyncSessionLocal", lambda: db)
    monkeypatch.setattr(watchdog, "sync_create_notification", notify)
    monkeypatch.setattr(watchdog, "_progress_watermarks", {88: {"one": (1, -10000)}})
    with organization_scope(88):
        watchdog._reconcile_once()
    assert db.commit.call_count == 1
    notify.assert_not_called()


def test_workbook_expansion_guard(monkeypatch):
    import io
    from zipfile import ZipFile, ZIP_DEFLATED
    from utils import file_utils as files
    buf = io.BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as archive:
        archive.writestr("xl/worksheets/sheet1.xml", "<sheet><row><c r='XFD999999'/></row></sheet>")
    with pytest.raises(files.FileReadError, match="cell limit"):
        files.sheet_rows(buf.getvalue(), "huge.xlsx")
    monkeypatch.setattr(files, "MAX_EXPANDED", 20)
    with pytest.raises(files.FileReadError, match="size limit"):
        files.sheet_rows(buf.getvalue(), "tiny.xlsx")
    monkeypatch.setattr(files, "MAX_COLUMNS", 1)
    with pytest.raises(files.FileReadError, match="column"):
        files.sheet_rows(b"one,two\\n", "test.csv")


@pytest.mark.asyncio
async def test_upload_rollback_commit_and_replay(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from unittest.mock import Mock
    from utils import file_utils
    from services import uploads
    monkeypatch.setattr(file_utils, "UPLOAD_BASE_DIR", tmp_path)
    raw = b'Name,Email\n"A,\nB", Ex@Example.org \nC,ex@example.org\nD,d@example.org\n'
    assert uploads.prepare(raw, "test.csv") == (["ex@example.org", "d@example.org"], 1)
    with pytest.raises(HTTPException) as exc:
        uploads.prepare(b"Email\n", "test.csv", external=True)
    assert exc.value.detail["code"] == "empty_file"
    db = AsyncMock()
    db.add = Mock()
    charge = AsyncMock(side_effect=HTTPException(402, "Insufficient credits"))
    monkeypatch.setattr(controls, "charge", charge)
    with organization_scope(1):
        args = db, raw, "test.csv", "test.csv", False
        with pytest.raises(HTTPException) as exc:
            await uploads.accept(*args, api_key_id=99)
        assert exc.value.status_code == 402
        db.rollback.assert_awaited_once()
        assert not list(tmp_path.iterdir())
        charge.side_effect = None
        job, key, prepared, _ = await uploads.accept(*args, api_key_id=99)
        assert charge.await_args.args[1:] == ("API key 99", "upload.accepted", 2, job)
        assert uploads.prepare(*uploads.original_content(key, "test.csv")) == prepared
        db.commit.assert_awaited_once()
        db.flush.assert_awaited_once()
        db.commit.side_effect = OSError("acknowledgement lost")
        with pytest.raises(OSError):
            await uploads.accept(*args, api_key_id=99)
        assert len(list(tmp_path.glob("*/test.csv"))) == 2


@pytest.mark.asyncio
async def test_upload_admission_recovers():
    from fastapi import HTTPException
    from services.uploads import upload_slot
    async with upload_slot(), upload_slot():
        with pytest.raises(HTTPException) as exc:
            async with upload_slot():
                pytest.fail("third upload admitted")
        assert exc.value.status_code == 503
    async with upload_slot():
        pass


def test_large_csv_preserves_canonical_order_and_legacy_encoding():
    from services.uploads import prepare
    raw = b"Name,email\r\n" + b"".join(
        f"\u00e4,u{i % 50000}@example.org\r\n".encode("cp1252") for i in range(100000))
    addresses, duplicates = prepare(raw, "data.csv")
    assert len(addresses) == duplicates == 50000
    assert addresses[-1] == "u49999@example.org"


@pytest.mark.asyncio
async def test_crm_bulk_read_and_suppression(monkeypatch):
    from services import crm_sync
    db = AsyncMock()
    db.__aenter__.return_value = db
    db.execute.return_value = [NS(email="x@example.org", verdict="safe", held=True),
                               NS(email="y@example.org", verdict="safe", held=False)]
    db.scalars.return_value = ["held.org"]
    monkeypatch.setattr(crm_sync, "ApiSession", lambda: db)
    with organization_scope(11):
        result = await crm_sync.page_statuses(
            {"x@example.org", "y@example.org", "z@held.org", "unknown@example.org"}, False)
    assert result == {"x@example.org": "suppressed", "y@example.org": "safe", "z@held.org": "suppressed"}
    db.execute.assert_awaited_once()
    db.scalars.assert_awaited_once()


@pytest.mark.asyncio
async def test_lost_retry_lease_does_not_update_pending_row():
    from datetime import datetime, timedelta
    from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
    from models.models import SmtpRetryQueue
    from models.tenant import WorkspaceSession
    from tasks.retry_scheduler import _update_queue_entry

    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(SmtpRetryQueue.__table__.create)
        async with AsyncSession(engine, sync_session_class=WorkspaceSession) as db:
            with organization_scope(75):
                lease = datetime(2026, 1, 2)
                db.add(SmtpRetryQueue(id=1, email="a@example.org", domain="example.org",
                                      mx_host="mx.example.org", mx_records=["mx.example.org"],
                                      attempt=1, max_attempts=3, status="pending", last_outcome="timeout", next_retry_at=lease))
                await db.commit()
                await _update_queue_entry(db, 1, 2, None, "failed", lease_until=lease - timedelta(seconds=30))
                assert (await db.get(SmtpRetryQueue, 1)).status == "pending"
                await _update_queue_entry(db, 1, 2, None, "failed", lease_until=lease)
                assert (await db.get(SmtpRetryQueue, 1)).status == "failed"
    finally:
        await engine.dispose()


def test_worker_shutdown_closes_loop_even_before_first_query():
    from utils import executor
    pool = executor.init_executor(1)
    try:
        loop = pool.submit(executor.worker_loop).result()
        assert pool.submit(executor.worker_loop).result() is loop
    finally:
        executor.shutdown_executor()
    assert loop.is_closed()


def test_watchdog_honors_orphan_cancellation(monkeypatch):
    from unittest.mock import Mock
    from tasks import job_watchdog as watchdog
    from models.models import JobStatus
    job = NS(job_id="one", processed=1, total=3, started_at=None, cancel_requested=True)
    db = Mock()
    db.execute.side_effect = [Mock(scalars=lambda: NS(all=lambda: [job])), NS(rowcount=1)]
    monkeypatch.setattr(watchdog, "SyncSessionLocal", lambda: db)
    monkeypatch.setattr(watchdog, "_progress_watermarks", {88: {"one": (1, -10000)}})
    with organization_scope(88):
        watchdog._reconcile_once()
    assert db.execute.call_args.args[0].compile().params["status"] == JobStatus.cancelled
    db.commit.assert_called_once()


@pytest.mark.skipif(os.getenv("TEST_TENANTS") != "1", reason="Disposable MySQL required")
@pytest.mark.asyncio
async def test_concurrent_uploads_cannot_spend_same_credit(tmp_path, monkeypatch):
    from uuid import uuid4
    from fastapi import HTTPException
    from sqlalchemy import select
    from models.database import ApiSession, api_engine, sync_engine
    from models.identity import organizations
    from models.models import Job
    from models.operations import Activity, Subscription
    from services.uploads import accept
    from utils import file_utils

    monkeypatch.setattr(file_utils, "UPLOAD_BASE_DIR", tmp_path)
    with sync_engine.begin() as connection:
        org = connection.execute(organizations.insert().values(
            slug=uuid4().hex, name="Concurrent acceptance")).inserted_primary_key[0]

    async def submit(key):
        async with ApiSession() as db:
            try:
                return await accept(db, b"Email\na@example.org\nA@example.org\n",
                                    "data.csv", "data.csv", False, api_key_id=key)
            except HTTPException as exc:
                assert exc.status_code == 402
                return None

    try:
        with organization_scope(org):
            async with ApiSession() as db:
                db.add(Subscription(credits=1))
                await db.commit()
            replies = await asyncio.gather(submit(None), submit(101))
            assert replies.count(None) == 1
            job_id, key, prepared, _ = next(result for result in replies if result)
            assert prepared == (["a@example.org"], 1)
            assert len(list(tmp_path.rglob("data.csv"))) == 1
            async with ApiSession() as db:
                assert (await db.scalars(select(Subscription.credits))).one() == 0
                assert (await db.scalars(select(Job.job_id))).one() == job_id
                assert (await db.scalars(select(Activity.units))).one() == 1
    finally:
        await api_engine.dispose()


def test_multiple_export_pairs_scanned_once_with_business_values():
    from api.v1.endpoints.bulk import _source_columns
    header = ["Email", "Score", "Status", "Score", "Status", "Score", "Status"]
    rows = iter([["a@example.org", "70", "Safe", "80", "Safe", "90", "Safe"],
                 ["b@example.org", "10", "Lead", "50", "Risky", "70", "Risky"]])
    assert _source_columns(header, rows, 0) == [0, 1, 2]


@pytest.mark.asyncio
async def test_cancellation_during_file_write_precedes_billing(tmp_path, monkeypatch):
    from threading import Event
    from utils import file_utils
    from services import uploads
    started, finish = Event(), Event()
    stage = uploads._stage

    def slow_write(path, content):
        started.set()
        assert finish.wait(5)
        stage(path, content)

    charge = AsyncMock()
    monkeypatch.setattr(controls, "charge", charge)
    monkeypatch.setattr(file_utils, "UPLOAD_BASE_DIR", tmp_path)
    monkeypatch.setattr(uploads, "_stage", slow_write)
    with organization_scope(1):
        task = asyncio.create_task(uploads.accept(
            AsyncMock(), b"Email\na@example.org\n", "a.csv", "a.csv", False))
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not list(tmp_path.iterdir())
    charge.assert_not_awaited()


@pytest.mark.asyncio
async def test_invalid_auth_fields_are_not_echoed_and_export_headers_are_visible():
    from main import app
    from utils.config import settings
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v1/auth/reset-password",
                                     json={"token": "dummy-token", "password": "short-test"},
                                     headers={"Origin": settings.cors_origins_list[0]})
        assert response.status_code == 422
        assert "short-test" not in response.text and "dummy-token" not in response.text
        assert {item["loc"][-1] for item in response.json()["detail"]} == {"password", "token"}
        headers = response.headers["access-control-expose-headers"].lower()
        assert all(name in headers for name in ("x-original-available", "x-available-results", "x-job-total"))
        missing = await client.post("/api/v1/auth/reset-password", json={"password": "dummy-test-password"})
        assert missing.status_code == 422 and "dummy-test-password" not in missing.text


def test_resolver_settings_validation():
    from pydantic import ValidationError
    from utils.config import Settings

    options = {"DATABASE_URL": "mysql+pymysql://fixture@127.0.0.1:1/test", "_env_file": None}
    assert Settings(**options, DNS_SERVERS=["::1"], DNS_TIMEOUT=0.5).DNS_SERVERS == ["::1"]
    for invalid in ({"DNS_SERVERS": []}, {"DNS_SERVERS": ["bad host"]}, {"DNS_TIMEOUT": 0}):
        with pytest.raises(ValidationError):
            Settings(**options, **invalid)


@pytest.mark.asyncio
async def test_completed_membership_uses_checkpoint_when_link_moved(monkeypatch):
    from api.v1.endpoints import email_reports
    from models.models import JobStatus
    from utils.timezone import utc_now_naive
    db = AsyncMock()
    db.scalar.side_effect = [NS(status=JobStatus.completed, s3_key="local:job/file.csv",
                                total=2, created_at=utc_now_naive()), 1, 2]
    monkeypatch.setattr(email_reports, "_upload_addresses", lambda *_: pytest.fail("file read"))
    with organization_scope(77):
        scope = await email_reports._upload_scope("job", db)
    assert "job_results.email" in str(scope)
    assert "emails.verified_at" in str(scope)


@pytest.mark.asyncio
async def test_oversize_file_rejected_before_billing(monkeypatch):
    from fastapi import HTTPException
    from api.v1.endpoints import bulk
    from services.uploads import MAX_FILE_SIZE_MB
    size = MAX_FILE_SIZE_MB * 1024 * 1024 + 1
    file = NS(filename="large.csv", read=AsyncMock(return_value=b"x" * size))
    charge = AsyncMock()
    monkeypatch.setattr(controls, "charge", charge)
    with pytest.raises(HTTPException) as error:
        await bulk.bulk_upload(file, db=AsyncMock())
    file.read.assert_awaited_once_with(size)
    assert error.value.status_code == 413
    charge.assert_not_awaited()
