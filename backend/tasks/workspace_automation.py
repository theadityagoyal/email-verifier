"""Single-worker, opt-in maintenance. Only operator-configured endpoints receive events."""
import asyncio
from datetime import timedelta
import hashlib
import hmac
import json
import time
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from sqlalchemy import select, or_, func, exists

from models.database import ApiSession, api_engine
from models.models import Email, Notification, NotificationType, SmtpRetryQueue
from validators.smtp_policy import budget_for
from models.operations import Activity, Subscription
from models.tenant import organization_id, organization_scope
from services.controls import blocked, charge, lock_plan, log_event
from services.email_service import verify_email
from utils.config import settings
from utils.logging import get_logger
from utils.timezone import utc_now_naive

logger = get_logger(__name__)


def destination():
    config = settings.WORKSPACE_WEBHOOKS.get(str(organization_id()), {})
    url, secret = config.get("url", ""), config.get("secret", "")
    parsed = urlsplit(url)
    if parsed.scheme == "https" and parsed.hostname and not parsed.username and len(secret) >= 32:
        return url, secret
    return None


async def dispatch():
    target = destination()
    if not target:
        return
    async with ApiSession() as db:
        plan = await db.scalar(select(Subscription))
        if not plan or not plan.webhook:
            return
        events = (await db.scalars(select(Activity).where(Activity.id > plan.event_cursor)
                                   .order_by(Activity.id).limit(100))).all()
    if not events:
        return
    body = json.dumps([dict(id=e.id, action=e.action, units=e.units,
                            created_at=e.created_at.isoformat()+"Z") for e in events]).encode()
    stamp = str(int(time.time()))
    signature = hmac.new(target[1].encode(), stamp.encode()+b"."+body, hashlib.sha256).hexdigest()
    async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
        async with client.stream("POST", target[0], content=body, headers={
            "Content-Type":"application/json", "X-Event-Time":stamp, "X-Event-Signature":signature,
        }) as response:
            response.raise_for_status()
    async with ApiSession() as db:
        plan = await lock_plan(db)
        if plan.webhook:
            plan.event_cursor = max(plan.event_cursor, events[-1].id)
        await db.commit()


async def recheck():
    now = utc_now_naive()
    async with ApiSession() as db:
        plan = await db.scalar(select(Subscription).with_for_update())
        if not plan or not plan.recheck_days or not plan.next_run or plan.next_run > now:
            return
        plan.next_run = now + timedelta(minutes=5)
        cutoff = now - timedelta(days=plan.recheck_days)
        pending = exists(select(SmtpRetryQueue.id).where(SmtpRetryQueue.email == Email.email,
                                                          SmtpRetryQueue.status == "pending"))
        rows = (await db.execute(select(Email.id, Email.email, Email.verdict, Email.verified_at,
                                        Email.smtp_diagnostics).where(
            Email.verified_at < cutoff, Email.verdict.in_(("safe", "risky", "unknown")), ~blocked(), ~pending)
            .order_by(Email.verified_at, Email.id).limit(10))).all()
        if not rows:
            plan.next_run = now + timedelta(days=1)
        await db.commit()
    if settings.SMTP_CHECKS_PAUSED:
        return
    for row in rows:
        route = (row.smtp_diagnostics or {}).get("mx_route") or []
        if route and budget_for(route[0]).pause_seconds():
            continue
        async with ApiSession() as db:
            if not await db.scalar(select(Subscription.recheck_days)):
                return
            if not await db.scalar(select(Email.id).where(Email.id == row.id,
                    Email.verified_at == row.verified_at, ~blocked(), ~pending)):
                continue
            try:
                await charge(db, "Scheduler", "recheck.requested")
            except HTTPException as exc:
                if exc.status_code != 402:
                    raise
                plan = await lock_plan(db)
                plan.next_run = now + timedelta(days=1)
                log_event(db, "Scheduler", "recheck.paused", exc.detail)
                await db.commit()
                return
            await db.commit()
        result = await verify_email(row.email, force_fresh=True)
        async with ApiSession() as db:
            log_event(db, "Scheduler", "recheck.completed", f"{row.verdict} to {result.result}")
            if row.verdict == "safe" and result.result == "unsafe":
                db.add(Notification(title="Previously Safe address is now Unsafe", message=row.email,
                                    type=NotificationType.warning))
            await db.commit()


async def digest():
    async with ApiSession() as db:
        if not await db.scalar(select(Subscription.recheck_days)):
            return
        if await db.scalar(select(Activity.id).where(Activity.action == "quality.weekly",
                Activity.created_at >= utc_now_naive()-timedelta(days=7)).limit(1)):
            return
        counts = dict((await db.execute(select(Email.verdict, func.count()).group_by(Email.verdict))).all())
        summary = ", ".join(f"{counts.get(k,0):,} {k}" for k in
                            ("safe","risky","unsafe","unknown","processing","error"))
        db.add(Notification(title="Weekly verification report", message=summary, type=NotificationType.info))
        log_event(db, "Scheduler", "quality.weekly", summary)
        await db.commit()


async def run():
    while True:
        try:
            # Read only enabled organization IDs before entering their scoped sessions.
            async with api_engine.connect() as conn:
                orgs = list(await conn.scalars(select(Subscription.organization_id).where(
                    or_(Subscription.webhook.is_(True), Subscription.next_run <= utc_now_naive()))))
            for org in orgs:
                with organization_scope(org):
                    for operation in (dispatch, digest, recheck):
                        try:
                            await operation()
                        except Exception as exc:
                            logger.warning("automation_failed", organization=org,
                                           operation=operation.__name__, error=type(exc).__name__)
        except Exception as exc:
            logger.warning("automation_poll_failed", error=type(exc).__name__)
        await asyncio.sleep(60)
