"""Shared export exclusions and workspace accounting. Never change a verdict here."""
from sqlalchemy import select, exists, or_
from sqlalchemy.dialects.mysql import insert
from fastapi import HTTPException

from models.models import Email, DeliveryFeedback
from models.operations import Activity, Subscription, Suppression
from models.tenant import organization_id
from utils.timezone import utc_now_naive
from validators.score_calculator import TRUSTED_DOMAINS

BLOCKING = ("hard_bounce", "complaint", "trap_report")
PRESETS = {"safe", "marketing", "public", "custom", "retry", "invalid", "individual", "suppressed"}


def automatic_block(address, reason):
    stmt = insert(Suppression).values(organization_id=organization_id(), target=address,
                                      reason=reason, created_at=utc_now_naive())
    # A new event must never overwrite an explicit unsubscribe.
    return stmt.on_duplicate_key_update(target=stmt.inserted.target)


def blocked():
    def listed(column):
        return exists(select(Suppression.id).where(
            Suppression.organization_id == Email.organization_id, Suppression.target == column))
    return or_(listed(Email.email), listed(Email.domain), exists(select(DeliveryFeedback.id).where(
        DeliveryFeedback.organization_id == Email.organization_id,
        DeliveryFeedback.email_id == Email.id, DeliveryFeedback.outcome.in_(BLOCKING))))


def export_policy(query, status, preset):
    if preset and preset not in PRESETS:
        raise HTTPException(422, "Unknown export preset")
    if status == "safe" and preset in {"suppressed", "retry", "invalid"}:
        raise HTTPException(422, "Clear the Safe filter before exporting review lists.")
    if preset == "suppressed":
        return query.where(blocked())
    if preset == "retry":
        return query.where(Email.verdict.in_(("unknown", "error")))
    if preset == "invalid":
        return query.where(Email.verdict == "unsafe")
    if preset or status == "safe":
        query = query.where(Email.verdict == "safe", ~blocked())
    if preset in ("marketing", "individual"):
        query = query.where(Email.role_based.is_(False), Email.disposable.is_(False),
                            Email.catch_all.is_(False))
    if preset == "marketing":
        query = query.where(~exists(select(DeliveryFeedback.id).where(
            DeliveryFeedback.organization_id == Email.organization_id,
            DeliveryFeedback.email_id == Email.id, DeliveryFeedback.outcome == "soft_bounce")))
    if preset in ("public", "custom"):
        public = Email.domain.in_(sorted(TRUSTED_DOMAINS))
        query = query.where(public if preset == "public" else ~public)
    return query


def log_event(db, actor, action, detail="", units=0):
    db.add(Activity(actor=actor, action=action, detail=detail[:512], units=units))


async def lock_plan(db):
    org = organization_id()
    stmt = insert(Subscription).values(organization_id=org)
    await db.execute(stmt.on_duplicate_key_update(organization_id=org))
    return await db.scalar(select(Subscription).where(
        Subscription.organization_id == org).with_for_update().execution_options(populate_existing=True))


def debit(plan, units):
    if units < 1:
        raise ValueError("Units must be positive")
    if not plan.active or (plan.expires_at and plan.expires_at <= utc_now_naive()):
        raise HTTPException(402, "Workspace plan inactive or expired. Contact your administrator.")
    if plan.credits is not None:
        if plan.credits < units:
            raise HTTPException(402, "Insufficient workspace credits.")
        plan.credits -= units


async def charge(db, actor, action, units=1, detail=""):
    debit(await lock_plan(db), units)
    log_event(db, actor, action, detail, units)


async def single_charge(actor):
    from models.database import ApiSession
    async with ApiSession() as db:
        await charge(db, actor, "verification.requested")
        await db.commit()


async def suppressed_count(db, addresses):
    """Count each incoming address once even if its domain is blocked too."""
    if not await db.scalar(select(Suppression.id).limit(1)):
        return 0
    count = 0
    for start in range(0, len(addresses), 2000):
        chunk = addresses[start:start+2000]
        domains = {a.rpartition("@")[2] for a in chunk}
        hits = set(await db.scalars(select(Suppression.target).where(
            Suppression.target.in_(domains.union(chunk)))))
        count += sum(a in hits or a.rpartition("@")[2] in hits for a in chunk)
    return count
