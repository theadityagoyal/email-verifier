import asyncio
from pathlib import Path
"""
External developer API — bulk email verification.
Auth: X-API-Key header. Rate limit: api_key.bulk_limit_per_hour (default 5/hour).

Flow (async job pattern, same as the internal dashboard):
  1. POST /bulk           -> upload file, get job_id back immediately
  2. GET  /jobs/{job_id}   -> poll status until status == "completed"
  3. GET  /jobs/{job_id}/export -> download CSV of results
"""
import uuid

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, status, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession
from utils.status_buckets import classify_email_bucket, email_bucket_case
from sqlalchemy import func
from sqlalchemy import select

from models.database import get_db
from utils import job_metrics
from models.models import Job, Email, JobStatus, ApiKey
from api.external.v1.dependencies import rate_limit_bulk, rate_limit_job
from utils.email_utils import detect_email_column, unique_upload_emails
from utils.file_utils import upload_directory, read_upload_file, FileReadError, SUPPORTED_EXTENSIONS, is_supported_filename, sanitize_filename
from utils.usage_logger import log_api_usage
from utils.logging import get_logger
from utils.timezone import utc_now_naive
from tasks.bulk_processor import process_bulk_job_sync

router = APIRouter(tags=["External API - Bulk"])
logger = get_logger(__name__)

MAX_FILE_SIZE_MB = 50



def _read_file(content: bytes, filename: str) -> pd.DataFrame:
    """Read CSV or Excel bytes into a DataFrame, raising HTTPException on failure."""
    try:
        return read_upload_file(content, filename)
    except FileReadError as e:
        raise HTTPException(
            status_code=400,
            detail={"code": "file_read_error", "message": str(e)},
        )


def _count_unique_and_duplicates(df: pd.DataFrame, email_col: str) -> tuple[list[str], int]:
    """Normalize + dedupe emails (mandatory bulk dedup — see internal
    api/v1/endpoints/bulk.py for the identical logic)."""
    return unique_upload_emails(df, email_col)


@router.post("/bulk", status_code=status.HTTP_202_ACCEPTED)
async def external_bulk_upload(
    file: UploadFile = File(...),
    force_fresh: bool = False,
    db: AsyncSession = Depends(get_db),
    background_tasks: BackgroundTasks = BackgroundTasks(),
    api_key: ApiKey = Depends(rate_limit_bulk),
):
    """Upload a CSV/Excel file for bulk email verification. Returns a job_id to poll.

    Args:
        force_fresh: If true, bypass TTL cache and force fresh DNS/SMTP checks for all emails
    """
    # Tracks the actual HTTP status returned, for usage logging in `finally`
    # below. Starts at 202 (the endpoint's declared success status_code);
    # any HTTPException raised along the way overrides it with the real code.
    resp_status = status.HTTP_202_ACCEPTED
    try:
        original_filename = file.filename or ""
        safe_filename = sanitize_filename(original_filename)
        filename_lower = safe_filename.lower()
        if not is_supported_filename(filename_lower):
            raise HTTPException(
                status_code=400,
                detail={"code": "unsupported_format", "message": f"Only {', '.join(SUPPORTED_EXTENSIONS)} files accepted"},
            )

        content = await file.read(MAX_FILE_SIZE_MB * 1024 * 1024 + 1)
        if len(content) > MAX_FILE_SIZE_MB * 1024 * 1024:
            raise HTTPException(
                status_code=413,
                detail={"code": "file_too_large", "message": f"File too large. Max {MAX_FILE_SIZE_MB} MB"},
            )

        df = await asyncio.to_thread(_read_file, content, safe_filename)
        if df.empty:
            raise HTTPException(status_code=400, detail={"code": "empty_file", "message": "File is empty"})

        try:
            email_col = await asyncio.to_thread(detect_email_column, df)
        except ValueError as e:
            raise HTTPException(status_code=400, detail={"code": "no_email_column", "message": str(e)})

        unique_emails, duplicate_emails_removed = await asyncio.to_thread(_count_unique_and_duplicates, df, email_col)
        if any(len(address) > 255 for address in unique_emails):
            raise HTTPException(422, "Email column contains a value longer than 255 characters. Check the selected column.")
        total = len(unique_emails)

        if total == 0:
            raise HTTPException(status_code=400, detail={"code": "no_valid_emails", "message": "No valid emails found in file"})

        job_id = str(uuid.uuid4())

        # Sanitize filename for filesystem use (prevents path traversal)
        s3_key = f"local:{job_id}/{safe_filename}"

        try:
            folder = upload_directory() / job_id
            await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread((folder / safe_filename).write_bytes, content)
            s3_key = f"local:{job_id}/{safe_filename}"
            logger.info("external_bulk_save_success", job_id=job_id, path=s3_key)
        except OSError as e:
            logger.error("external_bulk_save_failed", job_id=job_id, error=str(e), exc_info=True)
            raise HTTPException(status_code=500, detail={"code": "storage_error", "message": "Failed to save uploaded file"})

        job = Job(
            job_id=job_id,
            file_name=original_filename,  # Store original for display/download
            s3_key=s3_key,
            status=JobStatus.processing,
            current_stage="uploading",
            progress_percent=0,
            estimated_time_remaining=None,
            started_at=None,
            completed_at=None,
            error_details=None,
            total=total,
            duplicate_emails_removed=duplicate_emails_removed,
            force_fresh=force_fresh,
            created_at=utc_now_naive(),
        )
        db.add(job)
        await db.commit()

        background_tasks.add_task(process_bulk_job_sync, job_id, s3_key, email_col, force_fresh)
        logger.info("external_bulk_job_dispatched", job_id=job_id, api_key_id=api_key.id, total=total)

        return {
            "success": True,
            "data": {
                "job_id": job_id,
                "status": "processing",
                "total_emails": total,
                "duplicate_emails_removed": duplicate_emails_removed,
            },
        }
    except HTTPException as he:
        resp_status = he.status_code
        raise
    except Exception:
        resp_status = 500
        raise
    finally:
        await log_api_usage(api_key.id, "bulk", resp_status)


@router.get("/jobs/{job_id}")
async def external_get_job_status(
    job_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(rate_limit_job),
):
    """Poll the status of a previously submitted bulk job."""
    job = (await db.execute(select(Job).where(Job.job_id == job_id))).scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail={"code": "job_not_found", "message": "Job not found"})

    from models.models import JobResult
    bucket = email_bucket_case()
    counts = dict((await db.execute(
        select(bucket, func.count()).where(Email.job_id == job_id).group_by(bucket)
    )).all())
    counts = dict((await db.execute(select(JobResult.bucket, func.count())
        .where(JobResult.job_id == job_id).group_by(JobResult.bucket))).all()) or counts
    cache_hit_rate = job_metrics.cache_hit_rate(job.reused_results, job.processed)

    return {
        "success": True,
        "data": {
            "job_id": job.job_id,
            "status": job.status.value,
            "current_stage": job.current_stage,
            "progress_percent": job_metrics.progress_percent(job.processed, job.total),
            "total": job.total,
            "processed": job.processed,
            "verified": counts.get("safe", 0),
            "invalid": counts.get("unsafe", 0),
            "risky": counts.get("risky", 0),
            "unknown": counts.get("unknown", 0),
            "estimated_time_remaining": job.estimated_time_remaining,
            "created_at": job.created_at.isoformat() if job.created_at else None,
            "completed_at": job.completed_at.isoformat() if job.completed_at else None,
            "error_message": job.error_message,
            "metrics": {
                "unique_emails": job.total,
                "duplicate_emails_removed": job.duplicate_emails_removed,
                "total_emails_seen": job.total + (job.duplicate_emails_removed or 0),
                "reused_results": job.reused_results,
                "newly_verified": job.newly_verified,
                "dns_checks_saved": job.dns_checks_saved,
                "smtp_checks_saved": job.smtp_checks_saved,
                "cache_hit_rate": cache_hit_rate,
            },
        },
    }


@router.get("/jobs/{job_id}/export")
async def external_export_job_results(
    job_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(rate_limit_job),
):
    """Download verification results for a completed job as CSV."""
    job = (await db.execute(select(Job).where(Job.job_id == job_id))).scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail={"code": "job_not_found", "message": "Job not found"})

    if job.status != JobStatus.completed:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "job_not_completed",
                "message": f"Job status is '{job.status.value}'. Wait until it's 'completed' before exporting.",
            },
        )

    from api.v1.endpoints.dashboard import _csv_export

    fields = ["email","domain","status","score","disposable","role_based","catch_all","mx_found","smtp_valid","verified_at","syntax_valid","domain_exists","spf_valid","dmarc_valid","smtp_outcome","smtp_response_code","sub_status","confidence","reason_code","result","provider","delivery_score","sending_action"]
    from models.models import JobResult
    from schemas.schemas import EmailVerifyResponse
    archived = await db.scalar(select(JobResult.id).where(JobResult.job_id == job_id).limit(1))
    statement = (select(JobResult.payload).where(JobResult.job_id == job_id) if archived else
                 select(Email).where(Email.job_id == job_id))

    def serialize(row):
        e = EmailVerifyResponse.model_validate(row[0]) if archived else row[0]
        verdict = classify_email_bucket(e.status, e.disposable, e.role_based, e.catch_all)
        assessment = getattr(e, "assessment", None) or {}
        return {
            "delivery_score": assessment.get("delivery_score"),
            "sending_action": assessment.get("action"),
            "email": e.email,
            "domain": e.domain,
            "result": verdict,
            "provider": (e.smtp_diagnostics or {}).get("provider", ""),
            "status": e.status.value if e.status else "",
            "score": None if verdict == "unknown" else e.score,
            "disposable": e.disposable,
            "role_based": e.role_based,
            "catch_all": e.catch_all,
            "mx_found": e.mx_found,
            "smtp_valid": e.smtp_valid,
            "verified_at": str(e.verified_at) if e.verified_at else "",
            "syntax_valid": "Yes" if e.syntax_valid else "No",
            "domain_exists": "Yes" if e.domain_exists else "No",
            "spf_valid": "Yes" if e.spf_valid is True else ("No" if e.spf_valid is False else ""),
            "dmarc_valid": "Yes" if e.dmarc_valid is True else ("No" if e.dmarc_valid is False else ""),
            "smtp_outcome": e.smtp_outcome if e.smtp_outcome is not None else "",
            "smtp_response_code": str(e.smtp_response_code) if e.smtp_response_code is not None else "",
            "sub_status": e.sub_status if e.sub_status is not None else "",
            "confidence": e.confidence if e.confidence is not None else "",
            "reason_code": e.reason_code if e.reason_code is not None else "",
        }

    return await _csv_export(db, statement, fields, serialize,
                             f"verified_{sanitize_filename(job.file_name)}", scalar=False)
