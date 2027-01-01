import asyncio

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from models.database import get_db
from models.models import Email, SmtpRetryQueue
from services.delivery_history import enrich_rows
from validators.smtp_policy import budget_for
from utils.config import settings
from api.v1.endpoints.auth import require_session, sessions
from services.controls import single_charge

from schemas.schemas import EmailVerifyRequest, EmailVerifyResponse
from services.email_service import PersistenceError, verify_email
from utils.logging import get_logger

router = APIRouter(prefix="/verify-email", tags=["Verification"])
logger = get_logger(__name__)
_active_checks = set()


@router.post("/status")
async def verification_status(payload: EmailVerifyRequest, db=Depends(get_db)):
    """Read the current workspace result without running or charging for another check."""
    from api.v1.endpoints.email_reports import _email_row
    record = await db.scalar(select(Email).where(Email.email == payload.email))
    if record is None:
        raise HTTPException(404, "No saved verification found.")
    item = _email_row(record)
    host = await db.scalar(select(SmtpRetryQueue.mx_host).where(
        SmtpRetryQueue.email == record.email, SmtpRetryQueue.status == "pending"))
    if host:
        budget = budget_for(host)
        return {"pending": True, "paused": settings.SMTP_CHECKS_PAUSED or not settings.SMTP_RETRY_ENABLED,
                "cooldown_seconds": max(budget.pause_seconds(), budget.recovery_wait())}
    await enrich_rows(db, [record], [item])
    return {"pending": False, "row": item}


def _finish_check(task):
    _active_checks.discard(task)
    if not task.cancelled() and task.exception():
        logger.warning("verification_task_failed", error_type=type(task.exception()).__name__)


async def meter_check(payload: EmailVerifyRequest, key=Depends(require_session)):
    if not payload.email.strip():
        raise HTTPException(400, "Email address cannot be empty")
    await single_charge(sessions[key][0]["email"])


@router.post("", response_model=EmailVerifyResponse, status_code=status.HTTP_200_OK,
             dependencies=[Depends(meter_check)])
async def verify_email_endpoint(payload: EmailVerifyRequest, force_fresh: bool = False):
    """
    Verify a single email address through the full validation pipeline.
    Checks: syntax, domain DNS, MX records, SMTP, disposable, role-based, catch-all.

    NOTE (smart verification reuse): actual persistence of the Email/Domain
    rows now happens INSIDE services.email_service.verify_email() itself,
    guarded by a per-email lock (utils/verification_lock.py) — this closes
    the race window where two overlapping requests for the same address
    could otherwise both run a full (duplicate) DNS/SMTP check. This
    endpoint no longer calls a separate _save_result step.

    Args:
        force_fresh: If true, bypass TTL cache and force fresh DNS/SMTP checks
    """
    email = payload.email

    logger.info(f"Starting email verification for: {email}", force_fresh=force_fresh)

    # Validate email is not empty after stripping (additional validation beyond schema)
    if not email or not email.strip():
        logger.warning("Empty email provided for verification")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email address cannot be empty"
        )

    # Show progress in the client. Only the shared check commits a result,
    # so duplicate callers cannot overwrite a completed verification.
    try:
        # Keep the address lock until the worker finishes even on a slow SMTP
        # connection. Do not start a second check or cancel an in-flight commit.
        task = asyncio.create_task(verify_email(email, force_fresh=force_fresh or payload.force_fresh))
        _active_checks.add(task)
        task.add_done_callback(_finish_check)
        async with asyncio.timeout(50):
            result = await asyncio.shield(task)
    except TimeoutError as exc:
        raise HTTPException(504, "Check still pending. Check recent results before retrying.") from exc
    except PersistenceError as exc:
        raise HTTPException(503, "Could not save verification. Please retry.") from exc
    except Exception as e:
        logger.error(f"Verification service failed for {email}: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Email verification service failed"
        )

    if result is None:
        logger.error(f"Verification service returned None for email: {email}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Email verification service failed"
        )

    logger.info(
        f"Email verification completed for {email}: {result.status.value} "
        f"(record_existed={result.record_existed}, dns_reused={result.dns_reused}, "
        f"smtp_reused={result.smtp_reused})"
    )

    return result
