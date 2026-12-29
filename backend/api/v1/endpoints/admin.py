"""Organization administrators manage only their workspace's API keys."""
import asyncio
import math
import time
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, func, delete, text
from .dashboard_common import IST_OFFSET, _day_start
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import get_db
from models.models import ApiKey, ApiKeyUsageLog, NotificationType, NotificationPriority
from schemas.schemas import (
    ApiKeyListItem, ApiKeyCreateRequest, ApiKeyCreateResponse,
    ApiKeyUsageResponse, DailyUsageItem,
)
from services.notification_service import async_create_notification
from api.v1.endpoints.auth import is_platform_admin, require_admin, require_platform_admin
from utils.config import settings
from utils.api_key import generate_api_key
from utils.logging import get_logger
from utils.timezone import utc_now_naive
from validators.disposable_checker import get_disposable_stats, refresh_disposable_list

router = APIRouter(prefix="/admin", tags=["Admin"])
logger = get_logger(__name__)


@router.get("/api-keys", response_model=list[ApiKeyListItem], dependencies=[Depends(require_admin)])
async def list_api_keys(db: AsyncSession = Depends(get_db)):
    """All API keys, newest first, with total call counts from the usage log."""
    keys = (
        await db.execute(select(ApiKey).order_by(ApiKey.created_at.desc()))
    ).scalars().all()

    count_rows = (
        await db.execute(
            select(ApiKeyUsageLog.api_key_id, func.count(ApiKeyUsageLog.id))
            .group_by(ApiKeyUsageLog.api_key_id)
        )
    ).all()
    counts_map = {row[0]: row[1] for row in count_rows}

    return [
        ApiKeyListItem(
            name=k.name,
            prefix=k.key_prefix,
            is_active=k.is_active,
            rate_limit_per_min=k.rate_limit_per_min,
            bulk_limit_per_hour=k.bulk_limit_per_hour,
            total_calls=counts_map.get(k.id, 0),
            last_used_at=k.last_used_at,
            created_at=k.created_at,
        )
        for k in keys
    ]


@router.post(
    "/api-keys",
    response_model=ApiKeyCreateResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin)],
)
async def create_api_key(payload: ApiKeyCreateRequest, db: AsyncSession = Depends(get_db)):
    """Create a new external API key. The full plaintext key is returned
    exactly once — only its SHA-256 hash is stored, same as the existing
    scripts/manage_api_keys.py CLI."""
    full_key, key_hash, key_prefix = generate_api_key()

    api_key = ApiKey(
        key_hash=key_hash,
        key_prefix=key_prefix,
        name=payload.name,
        is_active=True,
        rate_limit_per_min=payload.rate_limit_per_min,
        bulk_limit_per_hour=payload.bulk_limit_per_hour,
        created_at=utc_now_naive(),
    )
    db.add(api_key)
    await db.commit()

    logger.info("admin_api_key_created", prefix=key_prefix, name=payload.name)

    await async_create_notification(
        db,
        title="API Key Created",
        message=f'New API key "{payload.name}" created ({key_prefix}...).',
        type=NotificationType.success,
        priority=NotificationPriority.low,
        metadata={"prefix": key_prefix, "name": payload.name},
    )

    return ApiKeyCreateResponse(
        api_key=full_key,
        prefix=key_prefix,
        name=payload.name,
        rate_limit_per_min=payload.rate_limit_per_min,
        bulk_limit_per_hour=payload.bulk_limit_per_hour,
    )


@router.delete("/api-keys/{prefix}", status_code=204, dependencies=[Depends(require_admin)])
async def delete_api_key(prefix: str, db: AsyncSession = Depends(get_db)):
    key = await _get_key_or_404(db, prefix)
    await db.execute(delete(ApiKeyUsageLog).where(ApiKeyUsageLog.api_key_id == key.id))
    await db.delete(key)
    await db.commit()
    logger.info("admin_api_key_deleted", prefix=prefix)


async def _get_key_or_404(db: AsyncSession, prefix: str, *, lock: bool = True) -> ApiKey:
    stmt = select(ApiKey).where(ApiKey.key_prefix == prefix)
    key = (await db.execute(stmt.with_for_update() if lock else stmt)).scalar_one_or_none()
    if not key:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
    return key


@router.post("/api-keys/{prefix}/activate", dependencies=[Depends(require_admin)])
async def activate_api_key(prefix: str, db: AsyncSession = Depends(get_db)):
    key = await _get_key_or_404(db, prefix)
    key.is_active = True
    await db.commit()
    logger.info("admin_api_key_activated", prefix=prefix)

    await async_create_notification(
        db,
        title="API Key Activated",
        message=f'API key "{key.name or prefix}" ({prefix}...) was activated.',
        type=NotificationType.success,
        priority=NotificationPriority.low,
        metadata={"prefix": prefix, "name": key.name},
    )

    return {"message": "activated", "prefix": prefix}


@router.post("/api-keys/{prefix}/revoke", dependencies=[Depends(require_admin)])
async def revoke_api_key(prefix: str, db: AsyncSession = Depends(get_db)):
    key = await _get_key_or_404(db, prefix)
    key.is_active = False
    await db.commit()
    logger.info("admin_api_key_revoked", prefix=prefix)

    await async_create_notification(
        db,
        title="API Key Revoked",
        message=f'API key "{key.name or prefix}" ({prefix}...) was revoked.',
        type=NotificationType.warning,
        priority=NotificationPriority.medium,
        metadata={"prefix": prefix, "name": key.name},
    )

    return {"message": "revoked", "prefix": prefix}


@router.get(
    "/api-keys/{prefix}/usage",
    response_model=ApiKeyUsageResponse,
    dependencies=[Depends(require_admin)],
)
async def get_api_key_usage(
    prefix: str,
    days: int = Query(default=30, ge=1, le=365),
    db: AsyncSession = Depends(get_db),
):
    """Daily call counts for the last `days` days, split by endpoint (verify/bulk)."""
    key = await _get_key_or_404(db, prefix, lock=False)

    start_date = _day_start(days, utc_now_naive()) - IST_OFFSET
    rows = (
        await db.execute(
            select(
                func.date(func.timestampadd(text("MINUTE"), 330, ApiKeyUsageLog.created_at)).label("day"),
                ApiKeyUsageLog.endpoint,
                func.count(ApiKeyUsageLog.id),
            )
            .where(ApiKeyUsageLog.api_key_id == key.id, ApiKeyUsageLog.created_at >= start_date,
                   ApiKeyUsageLog.created_at < start_date + timedelta(days=days))
            .group_by("day", ApiKeyUsageLog.endpoint)
            .order_by("day")
        )
    ).all()

    daily_map: dict[str, dict] = {}
    for day, endpoint, count in rows:
        day_str = str(day)
        entry = daily_map.setdefault(day_str, {"date": day_str, "verify": 0, "bulk": 0})
        if endpoint in ("verify", "bulk"):
            entry[endpoint] = count

    daily = sorted(daily_map.values(), key=lambda d: d["date"])

    return ApiKeyUsageResponse(
        prefix=prefix,
        days=days,
        daily=[DailyUsageItem(**d) for d in daily],
    )


@router.get("/disposable-list-health", dependencies=[Depends(require_admin)])
async def disposable_list_health():
    return get_disposable_stats()


_next_refresh = 0.0
_refresh_running = False


@router.post("/disposable-list/refresh", dependencies=[Depends(require_platform_admin)])
async def disposable_list_refresh():
    """Manually trigger a refresh of the disposable domain list from upstream sources."""
    global _next_refresh, _refresh_running
    # Single ASGI loop. Reserve before yielding so concurrent admins share one limit.
    now = time.monotonic()
    if _refresh_running or now < _next_refresh:
        delay = max(1, math.ceil(_next_refresh - now))
        raise HTTPException(429, "Refresh already requested", headers={"Retry-After": str(delay)})
    _next_refresh = now + settings.DISPOSABLE_REFRESH_COOLDOWN
    _refresh_running = True
    try:
        success = await asyncio.to_thread(refresh_disposable_list)
    finally:
        _refresh_running = False
    return {"message": "refreshed" if success else "refresh failed", "success": success}


@router.get("/smtp-health")
async def smtp_health(profile=Depends(require_admin)):
    """Process-level signals only. No addresses, raw replies, IPs or tenant traffic."""
    from services.smtp_health import identity_health
    from validators.smtp_policy import provider_health
    from tasks.ses_feedback import state
    from models.tenant import organization_id
    return {
        "paused": settings.SMTP_CHECKS_PAUSED,
        "cooldown_seconds": settings.SMTP_POLICY_COOLDOWN,
        "providers": provider_health() if is_platform_admin(profile) else None,
        **({"ses": state.copy()} if organization_id() == settings.SES_ORGANIZATION_ID else {}),
        "identity": await asyncio.to_thread(identity_health),
    }
