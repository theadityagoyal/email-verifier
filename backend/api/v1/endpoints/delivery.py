from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import undefer
from sqlalchemy.ext.asyncio import AsyncSession

from api.v1.endpoints.auth import require_admin
from models.database import get_db
from models.models import Email, DeliveryFeedback, Domain
from services.delivery_history import provider_for, provider_metrics
from services.controls import BLOCKING, automatic_block
from services.dashboard_cache import cached_read
from utils.timezone import utc_now_naive
from validators.syntax_validator import canonical_email

router = APIRouter(tags=["Delivery feedback"])


class Report(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    verified_at: datetime
    outcome: Literal["delivered", "hard_bounce", "soft_bounce", "complaint", "trap_report", "clear"]


@router.post("/emails/feedback", dependencies=[Depends(require_admin)])
async def report_delivery(payload: Report, db: AsyncSession = Depends(get_db)):
    row = await db.scalar(select(Email).options(undefer(Email.verdict)).where(Email.email == canonical_email(payload.email)).with_for_update())
    if not row:
        raise HTTPException(404, "Address not found")
    verified_at = payload.verified_at
    if verified_at.tzinfo is not None:
        verified_at = verified_at.astimezone(timezone.utc).replace(tzinfo=None)
    if row.verified_at != verified_at or row.status.value in ("error", "processing"):
        raise HTTPException(409, "Verification changed. Refresh the list and try again.")
    # Reopening a cached result must not create additional samples.
    checked = row.smtp_checked_at if row.smtp_outcome and row.smtp_checked_at else row.verified_at
    previous = await db.scalar(select(DeliveryFeedback).where(
        DeliveryFeedback.email_id == row.id, DeliveryFeedback.checked_at == checked))
    # A manual clear is a durable decision for this check, even before SES arrives.
    # A null source_time prevents delayed automatic reports replacing it.
    if previous:
        previous.outcome = payload.outcome
        previous.source_time = None
        previous.recorded_at = utc_now_naive()
    else:
        hosts = None
        if row.mx_found and not row.smtp_diagnostics:
            hosts = await db.scalar(select(Domain.mx_records).where(Domain.domain == row.domain))
        provider, _ = provider_for(row.smtp_diagnostics, hosts)
        db.add(DeliveryFeedback(email_id=row.id, checked_at=checked, recorded_at=utc_now_naive(),
            provider=provider or "Unknown", verdict=row.verdict, outcome=payload.outcome))
    if payload.outcome in BLOCKING:
        await db.execute(automatic_block(row.email, payload.outcome))
    await db.commit()
    return {"outcome": payload.outcome}


@router.get("/emails/provider-metrics")
@cached_read(15)
async def delivery_metrics(db: AsyncSession = Depends(get_db)):
    return await provider_metrics(db)
