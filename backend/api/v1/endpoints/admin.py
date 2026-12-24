import asyncio
"""
Admin endpoints for the API Keys management dashboard.

Auth: POST /admin/login exchanges ADMIN_PASSWORD (from .env) for a stateless
signed token (see utils/admin_auth.py), valid 24 hours. Every other endpoint
here requires that token via the X-Admin-Token header (`require_admin`).
"""
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status, Request
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import get_db
from models.models import ApiKey, ApiKeyUsageLog, NotificationType, NotificationPriority
from schemas.schemas import (
    AdminLoginRequest, AdminLoginResponse,
    ApiKeyListItem, ApiKeyCreateRequest, ApiKeyCreateResponse,
    ApiKeyUsageResponse, DailyUsageItem,
)
from services.notification_service import async_create_notification
from utils.config import settings
from utils.admin_auth import create_admin_token, require_admin
from utils.api_key import generate_api_key
from utils.logging import get_logger
from utils.rate_limiter import RateLimiter
from utils.timezone import utc_now_naive
from validators.disposable_checker import get_disposable_stats, refresh_disposable_list

router = APIRouter(prefix="/admin", tags=["Admin"])
logger = get_logger(__name__)


def _get_client_ip(request: Request) -> str:
    """
    Extract the real client IP from a request behind a reverse proxy (Nginx).
    Nginx sets X-Forwarded-For (and X-Real-IP) per nginx.conf.
    We read the FIRST entry of X-Forwarded-For (the original client),
    falling back to request.client.host if the header is absent.
    """
    xff = request.headers.get("x-forwarded-for")
    if xff:
        # X-Forwarded-For can be a comma-separated list: "client, proxy1, proxy2"
        # The first entry is the original client IP
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


# Rate limiter for admin login attempts (5 attempts per minute to prevent brute force)
admin_login_rate_limiter = RateLimiter()


async def rate_limit_admin_login(request: Request) -> None:
    """Rate limit for admin login endpoint - 5 attempts per minute."""
    # Use real client IP (respecting X-Forwarded-For from Nginx) as the key
    # for rate limiting admin login attempts. This prevents shared lockout
    # across all users when behind a reverse proxy.
    client_host = _get_client_ip(request)
    key = f"admin_login:{client_host}"

    allowed, retry_after = admin_login_rate_limiter.check(key, 5, 60)  # 5 attempts per 60 seconds
    if not allowed:
        logger.warning("admin_login_rate_limit_exceeded", client_host=client_host)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "rate_limit_exceeded",
                "message": f"Too many login attempts. Please try again after {retry_after} seconds.",
            },
            headers={"Retry-After": str(retry_after)},
        )


@router.post("/login", response_model=AdminLoginResponse)
async def admin_login(request: Request, payload: AdminLoginRequest, _: None = Depends(rate_limit_admin_login)):
    """Exchange the admin password for a 24h signed token."""
    if not settings.ADMIN_PASSWORD or not secrets.compare_digest(payload.password, settings.ADMIN_PASSWORD):
        logger.warning("admin_login_failed")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid admin password")

    logger.info("admin_login_success")
    return AdminLoginResponse(token=create_admin_token())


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


async def _get_key_or_404(db: AsyncSession, prefix: str) -> ApiKey:
    key = (
        await db.execute(select(ApiKey).where(ApiKey.key_prefix == prefix))
    ).scalar_one_or_none()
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
    key = await _get_key_or_404(db, prefix)

    start_date = utc_now_naive() - timedelta(days=days)
    rows = (
        await db.execute(
            select(
                func.date(ApiKeyUsageLog.created_at).label("day"),
                ApiKeyUsageLog.endpoint,
                func.count(ApiKeyUsageLog.id),
            )
            .where(ApiKeyUsageLog.api_key_id == key.id, ApiKeyUsageLog.created_at >= start_date)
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


@router.post("/disposable-list/refresh", dependencies=[Depends(require_admin)])
async def disposable_list_refresh():
    """Manually trigger a refresh of the disposable domain list from upstream sources."""
    success = await asyncio.to_thread(refresh_disposable_list())
    return {"message": "refreshed", "success": success}
