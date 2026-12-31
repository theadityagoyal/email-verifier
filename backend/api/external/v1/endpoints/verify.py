"""
External developer API — single email verification.
Auth: X-API-Key header. Rate limit: api_key.rate_limit_per_min (default 60/min).
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from models.models import ApiKey
from schemas.schemas import EmailVerifyRequest
from services.email_service import PersistenceError, verify_email
from api.external.v1.dependencies import rate_limit_verify
from utils.usage_logger import log_api_usage
from utils.logging import get_logger

router = APIRouter(prefix="/verify", tags=["External API - Verification"])
logger = get_logger(__name__)


async def meter_check(payload: EmailVerifyRequest, api_key=Depends(rate_limit_verify)):
    from services.controls import single_charge
    # Keep the original 400 response and usage log in the handler.
    if not payload.email.strip():
        return
    await single_charge("API key " + str(api_key.id))


@router.post("", dependencies=[Depends(meter_check)])
async def external_verify_email(
    payload: EmailVerifyRequest,
    force_fresh: bool = False,
    api_key: ApiKey = Depends(rate_limit_verify),
):
    """
    Verify a single email address.

    Request body:  {"email": "someone@example.com"}
    Response:      {"success": true, "data": {...verification result...}}

    Args:
        force_fresh: If true, bypass TTL cache and force fresh DNS/SMTP checks

    NOTE (smart verification reuse): actual persistence of the Email/Domain
    rows now happens INSIDE services.email_service.verify_email() itself
    (per-email locked) — this endpoint no longer has a separate _save_result
    step, closing the duplicate-verification race for concurrent requests
    to the same address across internal + external API + bulk paths alike.
    """
    # Tracks the logical status of this response for usage logging below.
    # Auth/rate-limit failures (401/429) are logged separately inside the
    # rate_limit_verify dependency, since those never reach this point.
    resp_status = 200

    try:
        email = payload.email
        if not email or not email.strip():
            resp_status = 400
            return JSONResponse(status_code=resp_status, content={
                "success": False,
                "error": {"code": "invalid_request", "message": "Email address cannot be empty"},
            })

        # Only the shared verification writes the final status.
        try:
            result = await verify_email(email, force_fresh=force_fresh or payload.force_fresh)
        except PersistenceError:
            resp_status = 503
            return JSONResponse(status_code=resp_status, content={
                "success": False,
                "error": {"code": "save_failed", "message": "Could not save verification. Please retry."},
            })
        except Exception as e:
            logger.error("external_verify_failed", email=email, api_key_id=api_key.id, error=str(e), exc_info=True)
            resp_status = 500
            return JSONResponse(status_code=resp_status, content={
                "success": False,
                "error": {"code": "verification_failed", "message": "Email verification service failed"},
            })

        logger.info(
            "external_verify_success",
            email=email,
            api_key_id=api_key.id,
            status=result.status.value,
            dns_reused=result.dns_reused,
            smtp_reused=result.smtp_reused,
        )

        return {
            "success": True,
            "data": {
                "email": result.email,
                "domain": result.domain,
                "status": result.status.value,
                "result": result.result,
                "smtp_diagnostics": result.smtp_diagnostics,
                "mail_provider": result.mail_provider,
                "provider_source": result.provider_source,
                "delivery_history": result.delivery_history,
                "assessment": result.assessment,
                "score": result.score,
                "syntax_valid": result.syntax_valid,
                "domain_exists": result.domain_exists,
                "mx_found": result.mx_found,
                "smtp_valid": result.smtp_valid,
                "disposable": result.disposable,
                "role_based": result.role_based,
                "catch_all": result.catch_all,
                "verified_at": result.verified_at.isoformat() if result.verified_at else None,
                "sub_status": result.sub_status,
                "confidence": result.confidence,
                "reason_code": result.reason_code,
                "smtp_outcome": result.smtp_outcome,
                "smtp_response_code": result.smtp_response_code,
                "spf_valid": result.spf_valid,
                "dmarc_valid": result.dmarc_valid,
                "reuse": {
                    "record_existed": result.record_existed,
                    "dns_reused": result.dns_reused,
                    "smtp_reused": result.smtp_reused,
                },
            },
        }
    finally:
        await log_api_usage(api_key.id, "verify", resp_status)
