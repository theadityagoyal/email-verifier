import os
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from utils.timezone import utc_now_naive
from services.assessment import assess
from tasks.ses_feedback import parse, record
from services import email_service as service


def result(**kwargs):
    return SimpleNamespace(**dict(dict(score=100, result="safe", smtp_diagnostics={},
                                       catch_all=False, disposable=False), **kwargs))


@pytest.mark.parametrize("outcome,expected", [
    ("delivered", "previous_delivery"), ("hard_bounce", "previous_failure"),
    ("soft_bounce", "temporary_failure"), (None, "unconfirmed")])
def test_catch_all(outcome, expected):
    item = result(result="risky", catch_all=True)
    a = assess(item, {"latest": outcome})
    assert a["catch_all_evidence"] == expected and a["delivery_score"] <= 70
    assert item.result == "risky" and a["action"] != "reviewed"


@pytest.mark.parametrize("reason", ["trap_report", "complaint"])
def test_suppression(reason):
    assert assess(result(), {reason: 1})["action"] == "hold"


def test_domain_sample_and_blocks():
    assert assess(result(smtp_diagnostics={"gateway": True}))["action"] == "confirm"
    assert assess(result(), {}, (9, 9))["delivery_score"] == 100
    assert assess(result(), {}, (10, 5))["delivery_score"] == 60
    item = result(result="unknown", smtp_diagnostics={"policy_detail": "spamhaus"})
    assert assess(item, {"latest": "delivered"})["delivery_score"] is None


@pytest.mark.parametrize("kind,details,expected", [
    ("Bounce", {"bounceType":"Permanent","bouncedRecipients":[{"emailAddress":"a@example.org"}]}, "hard_bounce"),
    ("Bounce", {"bounceType":"Transient","bouncedRecipients":[{"emailAddress":"a@example.org"}]}, "soft_bounce"),
    ("Delivery", {"recipients":["a@example.org","other@example.org"]}, "delivered"),
    ("Complaint", {"complainedRecipients":[{"emailAddress":"a@example.org"}]}, "complaint")])
def test_ses(kind, details, expected):
    stamp = "2026-01-01T00:00:00Z"
    event = {"mail":{"timestamp":stamp,"destination":["a@example.org"]},
             "eventType":kind,kind.lower():dict(details, timestamp=stamp)}
    body = json.dumps({"Type":"Notification","TopicArn":"test","Message":json.dumps(event)})
    assert parse(body, "test") == [("a@example.org", datetime(2026,1,1), datetime(2026,1,1), expected)]
    with pytest.raises(ValueError):
        parse(body, "other")


@pytest.mark.asyncio
async def test_failed_save_does_not_count(monkeypatch):
    sessions = []
    def broken():
        session = AsyncMock()
        session.__aenter__.return_value = session
        sessions.append(session)
        return session
    monkeypatch.setattr(service, "verification_session", broken)
    monkeypatch.setattr(service.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(service, "async_upsert_email",
                        AsyncMock(side_effect=OperationalError("", (), Exception("disconnect"))))
    with pytest.raises(service.PersistenceError):
        await service._persist_result(result(status="verified"), "job", datetime.now())
    assert len(sessions) == 3
    for session in sessions:
        session.run_sync.assert_not_called()
        session.commit.assert_not_called()


@pytest.mark.skipif(os.getenv("TEST_TENANTS") != "1", reason="Disposable MySQL required")
@pytest.mark.asyncio
async def test_bulk_and_ses_mysql(monkeypatch):
    from models.database import SyncSessionLocal
    from models.models import Job, JobStatus, JobResult, DeliveryFeedback
    from models.tenant import organization_scope
    from validators.smtp_validator import SmtpOutcome, SmtpResult
    from tasks.bulk_processor import _update_job_counter
    from api.v1.endpoints.bulk import _apply_live_job_bucket_counts
    from schemas.schemas import JobStatusResponse
    address = "contact@example.org"
    monkeypatch.setattr(service, "is_disposable", lambda _: False)
    for name, value in (("async_check_domain_exists", True), ("async_get_mx_records", ["mx.example.org"]),
                        ("async_get_spf_record", None), ("async_get_dmarc_record", None)):
        monkeypatch.setattr(service, name, AsyncMock(return_value=value))
    from models.identity import organizations
    from models.database import sync_engine
    with sync_engine.begin() as conn:
        org = conn.execute(organizations.insert().values(slug=uuid4().hex, name="Quality")).inserted_primary_key[0]
    with organization_scope(org):
        for outcome in (SmtpOutcome.VALID, SmtpOutcome.INVALID):
            key = str(uuid4())
            with SyncSessionLocal() as db:
                db.add(Job(job_id=key, total=1, status=JobStatus.processing))
                db.commit()
            smtp = SmtpResult(outcome, 250 if outcome == SmtpOutcome.VALID else 550, "", False, False, {})
            monkeypatch.setattr(service, "async_verify_smtp", AsyncMock(return_value=smtp))
            item = await service.verify_email(address, job_id=key, force_fresh=True)
            with SyncSessionLocal() as db:
                _update_job_counter(db, key, item)
                db.commit()
                job = db.scalar(select(Job).where(Job.job_id == key))
                assert job.processed == 1 and job.status == JobStatus.completed
                if outcome == SmtpOutcome.VALID:
                    first = JobStatusResponse.model_validate(job)
        async with service.verification_session() as session:
            await _apply_live_job_bucket_counts(session, [first])
            assert first.verified == 1 and first.invalid == 0
        with SyncSessionLocal() as db:
            now = utc_now_naive() + timedelta(seconds=2)
            assert record(db, address, now, now, "delivered")
            db.commit()
            assert not record(db, address, now, now, "delivered")
            assert record(db, address, now, now, "complaint")
            db.commit()
            assert not record(db, address, now, now + timedelta(seconds=1), "delivered")
            assert db.scalar(select(DeliveryFeedback.outcome)) == "complaint"
        # Simulate a restart after the first checkpoint, with one duplicate in the sheet.
        import asyncio
        from tasks import bulk_processor
        from services import s3_service
        from api.v1.endpoints.bulk import export_job_results
        key = str(uuid4())
        content = b"email\ncontact@example.org\nother@example.org\nother@example.org\n"
        monkeypatch.setattr(s3_service, "download_file_from_s3", lambda _: content)
        with SyncSessionLocal() as db:
            db.add(Job(job_id=key, total=2, status=JobStatus.processing,
                       file_name="test.csv", s3_key="test.csv", force_fresh=True))
            db.commit()
        await service.verify_email(address, job_id=key, force_fresh=True)
        service.async_verify_smtp.reset_mock()
        from utils.executor import shutdown_executor
        try:
            await asyncio.to_thread(bulk_processor.process_bulk_job_sync, key, "test.csv")
        finally:
            await asyncio.to_thread(shutdown_executor, wait=True)
        assert service.async_verify_smtp.await_count == 1
        with SyncSessionLocal() as db:
            job = db.scalar(select(Job).where(Job.job_id == key))
            assert job.status == JobStatus.completed, job.error_message
            assert job.processed == 2 and job.duplicate_emails_removed == 1
        async with service.verification_session() as session:
            response = await export_job_results(key, session, "all")
            assert response.headers["X-Available-Results"] == "2"
    with organization_scope(org + 1), SyncSessionLocal() as db:
        assert not db.scalar(select(JobResult.id).where(JobResult.job_id == key))
