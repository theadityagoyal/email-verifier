"""Workspace quality, export controls and first-pass list comparison."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select, union_all

from api.v1.endpoints.auth import require_admin
from api.v1.endpoints.dashboard import _csv_export
from models.database import get_db
from models.models import Email, JobResult, Job, DeliveryFeedback
from models.operations import Suppression
from services.controls import BLOCKING, blocked, log_event
from services.dashboard_cache import cached_read, drop_workspace_reads
from validators.syntax_validator import canonical_email, validate_syntax

router = APIRouter(prefix="/tools", tags=["List management"])


class Block(BaseModel):
    target: str = Field(min_length=1, max_length=255)
    reason: Literal["manual", "unsubscribe", "complaint", "trap_report", "hard_bounce"]


def normalize_target(value):
    raw = value.strip().lower()
    address = canonical_email(raw if "@" in raw else "contact@" + raw)
    if not validate_syntax(address)[0] or len(address) > 254:
        raise HTTPException(422, "Enter one email address or exact domain.")
    return address if "@" in raw else address.split("@", 1)[1]


@router.get("/suppressions")
async def list_blocks(search: str = "", page: int = Query(1, ge=1), db=Depends(get_db)):
    stmt = select(Suppression).where(Suppression.target.contains(search.strip(), autoescape=True))
    rows = (await db.scalars(stmt.order_by(Suppression.id.desc()).offset(50*(page-1)).limit(51))).all()
    return {"more": len(rows) > 50, "items": [
        dict(id=r.id, target=r.target, reason=r.reason, created_at=r.created_at) for r in rows[:50]]}


@router.post("/suppressions")
async def suppress(payload: Block, admin=Depends(require_admin), db=Depends(get_db)):
    from sqlalchemy.exc import IntegrityError
    target = normalize_target(payload.target)
    entry = Suppression(target=target, reason=payload.reason)
    db.add(entry)
    log_event(db, admin["email"], "suppression.added", payload.reason)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "This address or domain is already suppressed.")
    drop_workspace_reads()
    return {"id": entry.id}


@router.delete("/suppressions/{entry_id}")
async def release(entry_id: int, admin=Depends(require_admin), db=Depends(get_db)):
    entry = await db.scalar(select(Suppression).where(Suppression.id == entry_id).with_for_update())
    if not entry:
        raise HTTPException(404, "Suppression not found")
    if await db.scalar(select(DeliveryFeedback.id).join(Email, Email.id == DeliveryFeedback.email_id)
                       .where(Email.email == entry.target, DeliveryFeedback.outcome.in_(BLOCKING)).limit(1)):
        raise HTTPException(409, "A blocking delivery report is still on file. Review it first.")
    log_event(db, admin["email"], "suppression.removed", entry.reason)
    await db.delete(entry)
    await db.commit()
    drop_workspace_reads()
    return {"removed": True}


@router.get("/providers")
@cached_read(60)
async def providers(db=Depends(get_db)):
    provider = func.coalesce(func.nullif(Email.smtp_diagnostics["provider"].as_string(), ""), "Unknown")
    def total(test):
        return func.sum(case((test, 1), else_=0))
    stmt = select(provider.label("provider"), func.count().label("addresses"),
                  total(Email.verdict == "safe").label("safe"),
                  total(Email.verdict == "unknown").label("unknown"),
                  total(Email.reason_code == "SMTP_RATE_LIMITED").label("limited"),
                  total(Email.smtp_diagnostics["reason"].as_string() == "rate_cooldown").label("cooldown"),
                  total(Email.smtp_diagnostics["reason"].as_string() == "local_capacity").label("capacity")
                  ).group_by(provider).order_by(func.count().desc())
    return [{key: value if key == "provider" else int(value) for key,value in row.items()}
            for row in (await db.execute(stmt)).mappings()]


async def snapshot(db, job_id):
    job = await db.scalar(select(Job).where(Job.job_id == job_id))
    if not job:
        raise HTTPException(404, "Upload not found")
    if job.status.value != "completed":
        raise HTTPException(409, "Choose a completed upload.")
    if not await db.scalar(select(JobResult.id).where(JobResult.job_id == job_id).limit(1)):
        raise HTTPException(409, "This upload has no saved first-pass results.")
    return job


@router.get("/quality")
async def quality(job_id: str, db=Depends(get_db)):
    job = await snapshot(db, job_id)
    counts = dict((await db.execute(select(JobResult.bucket, func.count()).where(
        JobResult.job_id == job_id).group_by(JobResult.bucket))).all())
    members = select(JobResult.email).where(JobResult.job_id == job_id)
    excluded = await db.scalar(select(func.count(Email.id)).where(Email.email.in_(members), blocked()))
    total = sum(counts.values())
    return dict(name=job.file_name, total=total, counts=counts, duplicates=job.duplicate_emails_removed,
                coverage=round(100*sum(counts.get(k, 0) for k in ("safe","risky","unsafe"))/total, 1),
                safe_share=round(100*counts.get("safe", 0)/total, 1), suppressed=excluded)


def comparison(a, b):
    def side(job, first):
        from sqlalchemy import literal
        return select(JobResult.email, literal(first).label("side"), JobResult.bucket).where(JobResult.job_id == job)
    items = union_all(side(a, 1), side(b, 2)).subquery()
    old = func.max(case((items.c.side == 1, items.c.bucket)))
    new = func.max(case((items.c.side == 2, items.c.bucket)))
    group = case((old.is_(None), "added"), (new.is_(None), "removed"),
                 (old != new, "changed"), else_="unchanged")
    return select(items.c.email, old.label("previous"), new.label("current"),
                  group.label("change")).group_by(items.c.email)


@router.get("/compare")
async def compare(before: str, after: str, download: bool = False, db=Depends(get_db)):
    if before == after:
        raise HTTPException(422, "Choose two different uploads.")
    jobs = [await snapshot(db, key) for key in (before, after)]
    stmt = comparison(before, after)
    if download:
        def serialize(row):
            data = dict(row._mapping)
            if data["email"].lstrip().startswith(("=", "+", "-", "@")):
                data["email"] = "'" + data["email"]
            return data
        return await _csv_export(db, stmt, ["email", "previous", "current", "change"],
                                 serialize, "comparison.csv", False)
    result = stmt.subquery()
    counts = dict((await db.execute(select(result.c.change, func.count()).group_by(result.c.change))).all())
    return dict(counts=counts, common=counts.get("changed", 0)+counts.get("unchanged", 0),
                duplicates=[j.duplicate_emails_removed for j in jobs])
