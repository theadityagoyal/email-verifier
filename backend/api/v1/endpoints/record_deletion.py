from services import bulk_dns
from services.deletion import prune_domains
from models.models import SmtpRetryQueue
from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from services.dashboard_cache import drop_workspace_reads
from services.controls import log_event
from models.database import get_db
from models.models import Email

router = APIRouter(tags=["Dashboard"])


@router.post("/domains/delete")
async def bulk_delete_domains(
    payload: dict = Body(...),
    db: AsyncSession = Depends(get_db),
):
    """FIX (audit #3): "Delete Selected" on the Domains page previously called
    an empty function - no API existed. Domains are aggregated LIVE from the
    Email table (see module docstring further up: Domain rows are only ever
    touched for mx_records caching), so "deleting a domain" means deleting
    every Email row under it, plus its Domain cache row if present."""
    domains = payload.get("domains") or []
    if not isinstance(domains, list) or not domains:
        raise HTTPException(status_code=400, detail="Provide a non-empty 'domains' list")

    domains = sorted({d.strip().lower() for d in domains if isinstance(d, str) and d.strip()})
    if not domains:
        raise HTTPException(status_code=400, detail="No valid domain names provided")

    email_result = await db.execute(delete(Email).where(Email.domain.in_(domains)))
    await db.execute(delete(SmtpRetryQueue).where(SmtpRetryQueue.domain.in_(domains)))
    await prune_domains(db, domains)
    log_event(db, "Workspace", "domains.deleted", f"{len(domains)} domains, {email_result.rowcount} addresses")
    await db.commit()
    drop_workspace_reads()
    bulk_dns.invalidate(domains=set(domains))

    return {
        "message": "deleted",
        "domains": domains,
        "emails_deleted": email_result.rowcount,
    }


@router.delete("/emails")
@router.delete("/emails/{email:path}")
async def delete_email(
    email: str,
    db: AsyncSession = Depends(get_db),
):
    existing = (await db.execute(select(Email).where(Email.email == email).with_for_update())).scalar_one_or_none()

    if not existing:
        raise HTTPException(status_code=404, detail="Email not found")

    domain = getattr(existing, "domain", None)
    await db.delete(existing)
    await db.flush()
    await db.execute(delete(SmtpRetryQueue).where(SmtpRetryQueue.email == email))
    if domain:
        await prune_domains(db, [domain])
    log_event(db, "Workspace", "address.deleted")
    await db.commit()
    drop_workspace_reads()
    if domain:
        bulk_dns.invalidate(domains={domain})
    return {"message": "deleted", "email": email}
