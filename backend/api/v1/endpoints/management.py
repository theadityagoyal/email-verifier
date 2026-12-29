from datetime import datetime, timezone, timedelta
from typing import Literal
import httpx

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, func

from api.v1.endpoints.auth import require_admin, require_platform_admin, is_platform_admin
from models.database import get_db, ApiSession
from models.identity import organizations
from models.operations import Activity, Subscription
from models.tenant import organization_scope
from services.controls import log_event, lock_plan
from services.contact_import import connectors, contact_page
from services.crm_sync import authorized, configuration
from tasks.workspace_automation import destination
from utils.timezone import utc_now_naive
from utils.config import settings

router = APIRouter(prefix="/tools", tags=["Workspace administration"])


@router.get("/operations", dependencies=[Depends(require_platform_admin)])
async def operations():
    from services.monitoring import monitor
    from models.database import api_engine
    return {**monitor.snapshot(), "db_checked_out": api_engine.pool.checkedout(),
            "db_capacity": settings.DB_POOL_SIZE + settings.DB_MAX_OVERFLOW}


class ContactRequest(BaseModel):
    provider: Literal["hubspot", "zoho", "salesforce", "mailchimp"]
    cursor: str = Field(default="", max_length=4096)


@router.get("/connectors", dependencies=[Depends(require_admin)])
async def available_connectors():
    return list(connectors())


@router.get("/sync-status", dependencies=[Depends(require_admin)])
async def sync_status():
    return configuration()


@router.post("/contacts")
async def contacts(data: ContactRequest, admin=Depends(require_admin), db=Depends(get_db)):
    config = connectors().get(data.provider)
    if not config:
        raise HTTPException(409, "Configure this connector for the workspace first.")
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            config = await authorized(client, data.provider, config)
            rows, cursor = await contact_page(client, data.provider, config, data.cursor)
    except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError):
        raise HTTPException(502, "Contact import failed. Check provider access and retry.") from None
    log_event(db, admin["email"], "contacts.read", f"{data.provider}: {len(rows)}")
    await db.commit()
    return {"rows":rows, "cursor":cursor}


class Automation(BaseModel):
    days: Literal[30, 60, 90] | None = None
    webhook: bool = False


class Plan(BaseModel):
    organization: str = Field(min_length=1, max_length=48)
    name: str = Field(min_length=1, max_length=64)
    active: bool
    expires_at: datetime | None
    unlimited: bool
    add_credits: int = Field(ge=0, le=1_000_000_000)


@router.get("/management")
async def management(admin=Depends(require_admin), db=Depends(get_db)):
    plan = await db.scalar(select(Subscription))
    now = utc_now_naive()
    usage = (await db.execute(select(Activity.action, func.sum(Activity.units))
        .where(Activity.created_at >= now - timedelta(days=30), Activity.units > 0)
        .group_by(Activity.action))).all()
    recent = (await db.execute(select(Activity.action, Activity.units, Activity.created_at)
        .where(Activity.created_at >= now - timedelta(days=30), Activity.units > 0)
        .order_by(Activity.id.desc()).limit(10))).mappings().all()
    return dict(recent=[dict(r) for r in recent], name=plan.name if plan else "Standard", credits=plan.credits if plan else None,
                active=not plan or plan.active, expires_at=plan.expires_at if plan else None,
                platform=is_platform_admin(admin), configured=bool(destination()),
                webhook=bool(plan and plan.webhook), days=plan.recheck_days if plan else None,
                next_run=plan.next_run if plan else None, usage={k:int(v) for k,v in usage})


@router.get("/activity", dependencies=[Depends(require_admin)])
async def activity(page: int = Query(1, ge=1), db=Depends(get_db)):
    rows = (await db.scalars(select(Activity).order_by(Activity.id.desc()).offset(50*(page-1)).limit(51))).all()
    return dict(more=len(rows)>50, items=[dict(id=r.id, actor=r.actor, action=r.action, detail=r.detail,
                                              units=r.units, created_at=r.created_at) for r in rows[:50]])


@router.post("/automation")
async def automation(data: Automation, admin=Depends(require_admin), db=Depends(get_db)):
    if data.webhook and not destination():
        raise HTTPException(409, "Configure the workspace HTTPS destination and secret on the server first.")
    plan = await lock_plan(db)
    if data.webhook and not plan.webhook:
        plan.event_cursor = await db.scalar(select(func.max(Activity.id))) or 0
    if "webhook" in data.model_fields_set:
        plan.webhook = data.webhook
    if "days" in data.model_fields_set and plan.recheck_days != data.days:
        # MySQL DATETIME rounds fractional seconds up on some installations.
        plan.next_run = utc_now_naive().replace(microsecond=0) if data.days else None
        plan.recheck_days = data.days
    log_event(db, admin["email"], "automation.updated",
              f"Recheck age: {plan.recheck_days or 'off'}, webhook: {plan.webhook}")
    await db.commit()
    return {"saved": True}


@router.get("/plan", dependencies=[Depends(require_platform_admin)])
async def target_plan(organization: str, db=Depends(get_db)):
    org = await db.scalar(select(organizations.c.id).where(organizations.c.slug == organization))
    if not org:
        raise HTTPException(404, "Organization not found")
    with organization_scope(org):
        async with ApiSession() as target:
            plan = await target.scalar(select(Subscription))
            return dict(name=plan.name if plan else "Standard", credits=plan.credits if plan else None,
                        active=not plan or plan.active, expires_at=plan.expires_at if plan else None)


@router.post("/plan")
async def plan_change(data: Plan, operator=Depends(require_platform_admin), db=Depends(get_db)):
    org = await db.scalar(select(organizations.c.id).where(organizations.c.slug == data.organization))
    if not org:
        raise HTTPException(404, "Organization not found")
    if not data.name.strip() or (data.unlimited and data.add_credits):
        raise HTTPException(422, "Provide a plan name and choose either unlimited or credits.")
    # Never change the tenant bound to the operator's existing session.
    with organization_scope(org):
        async with ApiSession() as target:
            plan = await lock_plan(target)
            plan.name = data.name.strip()
            plan.active = data.active
            expiry = data.expires_at
            plan.expires_at = expiry.astimezone(timezone.utc).replace(tzinfo=None) if expiry and expiry.tzinfo else expiry
            plan.credits = None if data.unlimited else (plan.credits or 0) + data.add_credits
            log_event(target, operator["email"], "plan.updated",
                      f"{plan.name}, active={plan.active}, added={data.add_credits}, balance={plan.credits}, expiry={plan.expires_at}")
            await target.commit()
            return {"credits": plan.credits, "name": plan.name}
