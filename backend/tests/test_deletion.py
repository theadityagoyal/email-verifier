import os
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from api.v1.endpoints import bulk, dashboard
from models.database import ApiSession, api_engine, sync_engine
from models.identity import organizations
from models.models import (Domain, Email, EmailStatus, Job, JobResult, JobStatus,
                           Notification, SmtpRetryQueue)
from models.tenant import organization_scope
from services import bulk_dns, job_counts, deletion
from utils import file_utils
from utils.timezone import utc_now_naive


@asynccontextmanager
async def workspace(org):
    with organization_scope(org):
        async with ApiSession() as db:
            yield db


@pytest.mark.skipif(os.getenv("TEST_TENANTS") != "1", reason="Disposable MySQL required")
@pytest.mark.asyncio
async def test_delete_upload_shared_records_and_scoped_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(file_utils, "UPLOAD_BASE_DIR", tmp_path)
    now = utc_now_naive()
    with sync_engine.begin() as conn:
        org, other = [conn.execute(organizations.insert().values(
            slug=uuid4().hex, name="Test")).inserted_primary_key[0] for _ in range(2)]
    a, b, legacy, active = [str(uuid4()) for _ in range(4)]
    unique, shared, old = "one@solo.test", "two@both.test", "three@both.test"

    def original(job, address):
        path = file_utils.local_upload_path(job, "list.csv")
        path.parent.mkdir(parents=True)
        path.write_text("email\n" + address + "\n")
        return path

    def retry(email, job):
        return SmtpRetryQueue(job_id=job, email=email, domain=email.split("@")[1],
            mx_host="mx.example.org", mx_records=[], next_retry_at=now, last_outcome="timeout")

    async with workspace(other) as db:
        db.add_all([Email(email=unique, domain="solo.test"), Domain(domain="solo.test"),
                    retry(unique, a), Notification(title="Other", message="x", extra_data={"job_id": a})])
        await db.commit()

    async with workspace(org) as db:
        for key in [a, b, legacy, active]:
            db.add(Job(job_id=key, file_name="list.csv", s3_key=f"local:{key}/list.csv",
                status=JobStatus.processing if key == active else JobStatus.completed,
                total=1, processed=0 if key == active else 1))
        await db.flush()
        path = original(a, unique)
        preserved = original(legacy, old)
        for key, address in [(a, unique), (b, shared)]:
            db.add(JobResult(job_id=key, email=address, bucket="safe", payload={}))
            db.add(Notification(title="Test", message="x", extra_data={"job_id":key}))
        for address in (unique, shared, old):
            db.add(Email(email=address, domain=address.split("@")[1], job_id=a,
                         status=EmailStatus.deliverable, verified_at=now-timedelta(days=91)))
        db.add_all([Domain(domain="solo.test"), Domain(domain="both.test"),
                    retry(unique, a), retry(shared, b), retry(old, legacy)])
        await db.commit()
        with pytest.raises(HTTPException) as exc:
            await bulk.delete_job(active, db)
        assert exc.value.status_code == 409
        opts = dict(page=1, size=20, min_emails=0, age="stale", db=db)
        assert (await dashboard.domain_report(**opts))["overview"]["old"] == [2, 3]
        job_counts._checkpoints[org, a] = (1, 1, {})
        bulk_dns._answers[org, a, "solo.test"] = (0, None)
        # If a legacy original cannot be read, deletion must fail closed.
        content = preserved.read_bytes()
        preserved.unlink()
        with pytest.raises(HTTPException) as missing:
            await bulk.delete_job(a, db)
        assert missing.value.status_code == 409 and path.exists()
        preserved.write_bytes(content)
        pending = await deletion.deletion_status(a, dashboard._upload_addresses, wait=0)
        assert pending.status_code == 202
        with organization_scope(other), pytest.raises(HTTPException) as unknown:
            await bulk.get_deletion_status(a)
        assert unknown.value.status_code == 404
        result = await bulk.get_deletion_status(a)
        await db.rollback()
        assert result["shared_kept"] == 2 and result["emails_deleted"] == 1
        assert not path.exists() and preserved.exists()
        assert (org, a) not in job_counts._checkpoints
        assert (org, a, "solo.test") not in bulk_dns._answers
        assert set(await db.scalars(select(JobResult.job_id))) == {b}
        assert set(await db.scalars(select(SmtpRetryQueue.email))) == {shared, old}
        assert [n.extra_data["job_id"] for n in await db.scalars(select(Notification))] == [b]
        assert dict((await db.execute(select(Email.email, Email.job_id))).all()) == {shared:b, old:legacy}
        assert set(await db.scalars(select(Domain.domain))) == {"both.test"}
        assert (await dashboard.domain_report(**opts))["overview"]["old"] == [1, 2]
        await dashboard.delete_email(shared, db)
        assert set(await db.scalars(select(SmtpRetryQueue.email))) == {old}
        assert await db.scalar(select(Domain.domain)) == "both.test"
        await dashboard.bulk_delete_domains({"domains":["both.test"]}, db)
        for model in (Domain, Email, SmtpRetryQueue):
            assert await db.scalar(select(model.id)) is None
        assert (await dashboard.domain_report(**opts))["total"] == 0
        assert await db.scalar(select(JobResult.job_id)) == b
    async with workspace(other) as db:
        for model in (Domain, Email, SmtpRetryQueue, Notification):
            assert await db.scalar(select(model.id)) is not None
    await api_engine.dispose()
