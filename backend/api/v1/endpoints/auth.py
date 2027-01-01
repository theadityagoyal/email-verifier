"""Self-service organization creation and durable bearer sessions."""
import asyncio
import hashlib
from datetime import timedelta
from utils.timezone import utc_now_naive
import ipaddress
import socket
import logging
import secrets
import time
from weakref import WeakValueDictionary

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import bindparam, select, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from accounts import password_hash
from models.database import api_engine
from models.identity import organizations, users, workspace_sessions as tickets
from models.tenant import current_org
from services import reset_mail
from utils.config import settings
from utils.rate_limiter import RateLimiter

router = APIRouter(prefix="/api/v1/auth", tags=["Workspace"])
bearer = HTTPBearer(auto_error=False)
limiter = RateLimiter()
sessions = {}
lifetime = 12 * 60 * 60
reset_lifetime = 15 * 60
# One active link per account per worker.
pending_resets = {}
_account_locks = WeakValueDictionary()
_delivery_locks = WeakValueDictionary()


def account_lock(user_id, locks=_account_locks):
    # Single event loop. Hold a strong reference through the async context.
    return locks.setdefault(user_id, asyncio.Lock())


logger = logging.getLogger(__name__)


class ForgotPassword(BaseModel):
    organization: str = Field(min_length=1, max_length=48)
    email: EmailStr = Field(max_length=254)


class ResetPassword(BaseModel):
    token: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    password: str = Field(min_length=12, max_length=256)


class Credentials(BaseModel):
    email: EmailStr = Field(max_length=254)
    password: str = Field(min_length=12, max_length=256)


class Login(Credentials):
    organization: str = Field(min_length=1, max_length=48)
    password: str = Field(min_length=1, max_length=256)


class Signup(Credentials):
    organization: str = Field(pattern=r"^[a-z][a-z0-9-]{0,47}$")
    name: str = Field(min_length=1, max_length=100)


async def client_ip(request):
    peer = request.client.host if request.client else "unknown"
    host = settings.AUTH_PROXY_HOST
    forwarded = request.headers.getlist("x-real-ip")
    if not host or len(forwarded) != 1:
        return peer
    try:
        # Compose service addresses may change after a container restart.
        address = ipaddress.ip_address(forwarded[0])
        peers = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(
            host, None, type=socket.SOCK_STREAM), timeout=1)
    except (ValueError, OSError, TimeoutError):
        return peer
    return str(address) if any(entry[4][0] == peer for entry in peers) else peer


async def throttle(request):
    allowed, delay = limiter.check(await client_ip(request), 30, 60)
    if not allowed:
        raise HTTPException(429, "Too many attempts. Try again in a minute.", headers={"Retry-After": str(delay)})


def issue(response, org_id, slug, name, email, role, salt):
    now = time.monotonic()
    for key, (_, expiry, _) in list(sessions.items()):
        if expiry <= now:
            del sessions[key]
    token = secrets.token_urlsafe(32)
    profile = dict(organization_id=org_id, organization=slug, name=name, email=email, role=role)
    sessions[token] = (profile, now + lifetime, salt)
    response.headers["Cache-Control"] = "no-store"
    return {**profile, "token": token, "expires_in": lifetime}


def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


async def persist(db, user_id, result, salt):
    now = utc_now_naive()
    await db.execute(tickets.delete().where(tickets.c.expires_at <= now))
    await db.execute(tickets.insert().values(
        digest=token_digest(result["token"]), user_id=user_id, role=result["role"],
        salt=salt, expires_at=now + timedelta(seconds=lifetime)))


_session_account = (select(users.c.role, users.c.salt, users.c.email, users.c.organization_id,
                           organizations.c.slug, organizations.c.name, tickets.c.expires_at)
    .select_from(tickets.join(users).join(organizations))
    .where(tickets.c.digest == bindparam("digest"), tickets.c.expires_at > bindparam("now"),
           tickets.c.salt == users.c.salt, tickets.c.role == users.c.role))
_pending_checks = {}


async def _lookup_session(batch):
    # Concurrent requests for the same session can wait for one connection.
    # Stop accepting joiners BEFORE the SELECT, so a later request never
    # reuses an earlier snapshot of the user's role or password salt.
    try:
        for attempt in range(2):
            try:
                async with api_engine.connect() as db:
                    if _pending_checks.get(batch) is asyncio.current_task():
                        _pending_checks.pop(batch)
                    return (await db.execute(_session_account, {
                        "digest": token_digest(batch[1]), "now": utc_now_naive(),
                    })).first()
            except DBAPIError as exc:
                # Retry only this read on a fresh connection. A later request
                # may already own the pending entry for the same session.
                if not exc.connection_invalidated:
                    raise
                if attempt:
                    raise HTTPException(503, "Session check unavailable. Try again.") from exc
    finally:
        if _pending_checks.get(batch) is asyncio.current_task():
            _pending_checks.pop(batch, None)


async def require_session(token: HTTPAuthorizationCredentials | None = Depends(bearer)):
    key = token.credentials if token else ""
    session = sessions.get(key)
    invalid = HTTPException(401, "Sign in to your workspace", headers={"WWW-Authenticate": "Bearer"})
    if not key or (session and session[1] <= time.monotonic()):
        sessions.pop(key, None)
        raise invalid
    batch = (asyncio.get_running_loop(), key)
    lookup = _pending_checks.get(batch)
    if lookup is None:
        lookup = asyncio.create_task(_lookup_session(batch))
        _pending_checks[batch] = lookup
    account = await asyncio.shield(lookup)
    if not session:
        if not account:
            raise invalid
        remaining = (account.expires_at - utc_now_naive()).total_seconds()
        restored = dict(organization_id=account.organization_id, organization=account.slug,
                        name=account.name, email=account.email, role=account.role)
        session = sessions.setdefault(key, (restored, time.monotonic()+remaining, account.salt))
    profile, expiry, salt = session
    if (not account or account.role != profile["role"] or account.salt != salt
            or sessions.get(key) is not session or expiry <= time.monotonic()):
        sessions.pop(key, None)
        raise invalid
    current_org.set(profile["organization_id"])
    return key


async def require_admin(key: str = Depends(require_session)):
    profile = sessions[key][0]
    if profile["role"] != "admin":
        raise HTTPException(403, "Organization admin access required")
    return profile


def is_platform_admin(profile):
    email = profile["email"].strip().casefold()
    return profile["role"] == "admin" and any(
        org == profile["organization"] and address.strip().casefold() == email
        for org, address in settings.PLATFORM_ADMINS)


async def require_platform_admin(profile=Depends(require_admin)):
    if not is_platform_admin(profile):
        raise HTTPException(403, "Platform administrator access required")
    return profile


async def credentials(payload):
    salt = secrets.token_hex(16)
    digest = await asyncio.to_thread(password_hash, payload.password, salt)
    return dict(email=payload.email.lower(), salt=salt, password_hash=digest)


async def deliver_reset(row, token, digest):
    async with account_lock(row.id, _delivery_locks):
        try:
            await asyncio.to_thread(reset_mail.send_reset, row.email, row.slug, token)
        except Exception as exc:
            logger.error("Password reset delivery failed (%s, SMTP %s)",
                         type(exc).__name__, getattr(exc, "smtp_code", "unknown"))
            return
        now = time.monotonic()
        for key, (owner, expiry) in list(pending_resets.items()):
            if owner.id == row.id or expiry <= now:
                pending_resets.pop(key, None)
        pending_resets[digest] = (row, now + reset_lifetime)
        logger.info("Password reset email accepted by mail provider")


@router.post("/forgot-password", status_code=202)
async def forgot_password(payload: ForgotPassword, request: Request, tasks: BackgroundTasks):
    await throttle(request)
    if not reset_mail.configured():
        raise HTTPException(503, "Password recovery email is not configured. Contact your administrator.")
    result = {"message": "If the account exists, a reset link will be sent to its work email."}
    async with api_engine.connect() as db:
        row = (await db.execute(
            select(users.c.id, users.c.organization_id, users.c.email, users.c.salt, organizations.c.slug)
            .select_from(users.join(organizations))
            .where(organizations.c.slug == payload.organization.strip().lower(),
                   users.c.email == payload.email.lower())
        )).first()
    if not row or not limiter.check(f"reset:{row.id}", 3, 900)[0]:
        return result
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).digest()
    tasks.add_task(deliver_reset, row, token, digest)
    return result


@router.post("/reset-password", status_code=204)
async def reset_password(payload: ResetPassword, request: Request):
    await throttle(request)
    invalid = HTTPException(400, "This reset link is invalid or expired. Request a new link.")
    digest = hashlib.sha256(payload.token.encode()).digest()
    pending = pending_resets.pop(digest, None)
    if not pending or pending[1] <= time.monotonic():
        raise invalid
    owner = pending[0]
    salt = secrets.token_hex(16)
    hashed = await asyncio.to_thread(password_hash, payload.password, salt)
    async with account_lock(owner.id):
        await change_password(owner, salt, hashed, invalid)


async def change_password(owner, salt, hashed, invalid):
    async with api_engine.begin() as db:
        changed = await db.execute(
            update(users).where(users.c.id == owner.id,
                                users.c.organization_id == owner.organization_id,
                                users.c.email == owner.email, users.c.salt == owner.salt)
            .values(salt=salt, password_hash=hashed)
        )
        if changed.rowcount != 1:
            raise invalid
        await db.execute(tickets.delete().where(tickets.c.user_id == owner.id))
    for key, (profile, _, _) in list(sessions.items()):
        if profile["organization_id"] == owner.organization_id and profile["email"] == owner.email:
            sessions.pop(key, None)


@router.post("/signup", status_code=201)
async def signup(payload: Signup, request: Request, response: Response):
    await throttle(request)
    name = payload.name.strip()
    if not name:
        raise HTTPException(422, "Enter the organization name.")
    account = await credentials(payload)
    try:
        async with api_engine.begin() as db:
            result = await db.execute(organizations.insert().values(name=name, slug=payload.organization))
            org_id = result.inserted_primary_key[0]
            user = await db.execute(users.insert().values(organization_id=org_id, role="admin", **account))
            issued = issue(response, org_id, payload.organization, name, account["email"], "admin", account["salt"])
            await persist(db, user.inserted_primary_key[0], issued, account["salt"])
    except IntegrityError:
        raise HTTPException(409, "Organization ID already registered. Sign in or contact its administrator.") from None
    return issued


@router.post("/login")
async def login(payload: Login, request: Request, response: Response):
    await throttle(request)
    async with api_engine.connect() as db:
        row = (await db.execute(select(users, organizations.c.slug, organizations.c.name)
               .select_from(users.join(organizations))
               .where(organizations.c.slug == payload.organization.strip().lower(),
                      users.c.email == payload.email.lower()))).first()
    actual = await asyncio.to_thread(password_hash, payload.password, row.salt if row else "00" * 16)
    if not row or not secrets.compare_digest(actual, row.password_hash):
        raise HTTPException(401, "Check your organization, email and password.")
    # A password reset may have committed during the off-thread password check.
    async with account_lock(row.id):
        async with api_engine.connect() as db:
            current_salt = await db.scalar(select(users.c.salt).where(
                users.c.id == row.id, users.c.organization_id == row.organization_id))
        if current_salt != row.salt:
            raise HTTPException(401, "Password changed. Sign in again.")
        issued = issue(response, row.organization_id, row.slug, row.name, row.email, row.role, row.salt)
        async with api_engine.begin() as db:
            await persist(db, row.id, issued, row.salt)
        return issued


@router.get("/me")
async def me(response: Response, key: str = Depends(require_session)):
    response.headers["Cache-Control"] = "no-store"
    return sessions[key][0]


@router.post("/logout", status_code=204)
async def logout(key: str = Depends(require_session)):
    async with api_engine.begin() as db:
        await db.execute(tickets.delete().where(tickets.c.digest == token_digest(key)))
    sessions.pop(key, None)


@router.get("/members")
async def members(admin=Depends(require_admin)):
    async with api_engine.connect() as db:
        return (await db.execute(select(users.c.email, users.c.role)
                .where(users.c.organization_id == admin["organization_id"])
                .order_by(users.c.id))).mappings().all()


@router.post("/members", status_code=201)
async def add_member(payload: Credentials, admin=Depends(require_admin)):
    account = await credentials(payload)
    try:
        async with api_engine.begin() as db:
            await db.execute(users.insert().values(organization_id=admin["organization_id"], role="member", **account))
    except IntegrityError:
        raise HTTPException(409, "This email is already registered in your organization.") from None
    from services.dashboard_cache import publish
    publish(admin["organization_id"], "members")
    return {"email": account["email"], "role": "member"}
