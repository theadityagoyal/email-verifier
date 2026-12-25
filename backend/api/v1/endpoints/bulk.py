import asyncio
from validators.syntax_validator import canonical_email
from pathlib import Path
import uuid
import os
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, status, BackgroundTasks, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, desc, delete, func, case
import io
import csv
from itertools import chain, islice
from urllib.parse import quote
import pandas as pd

from models.database import get_db
from utils import job_metrics
from models.models import Job, SmtpRetryQueue, Email, EmailStatus, JobStatus, NotificationType, NotificationPriority
from schemas.schemas import JobStatusResponse, BulkUploadResponse, JobCancelResponse
from services.notification_service import async_create_notification
from utils.logging import get_logger
from utils.status_buckets import classify_email_bucket, email_bucket_case
from utils.timezone import utc_now_naive
from services.job_activity import running_checks
from services.dashboard_cache import cached_read
from utils.email_utils import detect_email_column, unique_upload_emails
from utils.file_utils import upload_directory, local_upload_path, read_upload_file, FileReadError, SUPPORTED_EXTENSIONS, is_supported_filename, sanitize_filename


# Constants
MAX_FILE_SIZE_MB = 50



VALID_EXPORT_FILTERS = {"all", "safe", "risky", "unsafe", "unknown"}


async def _apply_live_job_bucket_counts(db: AsyncSession, responses: list[JobStatusResponse]) -> None:
    """Prefer immutable export counts and report the current queue separately."""
    job_ids = {response.job_id for response in responses}
    if not job_ids:
        return

    snapshots = (await db.execute(select(JobResult.job_id, JobResult.bucket, func.count())
        .where(JobResult.job_id.in_(job_ids)).group_by(JobResult.job_id, JobResult.bucket))).all()
    legacy = job_ids - {row[0] for row in snapshots}
    bucket_expr = email_bucket_case()
    rows = (
        await db.execute(
            select(Email.job_id, bucket_expr.label("bucket"), func.count(Email.id))
            .where(Email.job_id.in_(legacy))
            .group_by(Email.job_id, bucket_expr)
        )
    ).all() if legacy else []
    rows = list(rows) + list(snapshots)
    counts = {
        job_id: {"safe": 0, "risky": 0, "unsafe": 0, "unknown": 0, "error": 0}
        for job_id in job_ids
    }
    for job_id, bucket, count in rows:
        if bucket in counts[job_id]:
            counts[job_id][bucket] = count

    now = utc_now_naive()
    q = SmtpRetryQueue
    retries = (await db.execute(select(q.job_id, q.status, func.count(),
        func.sum(case((q.next_retry_at <= now, 1), else_=0)), func.min(q.next_retry_at))
        .where(q.job_id.in_(job_ids), q.status.in_(["pending", "failed"]))
        .group_by(q.job_id, q.status))).all()
    by_id = {r.job_id: r for r in responses}
    for job_id, state, total, due, oldest in retries:
        job = by_id[job_id]
        if state == "pending":
            job.retry_pending = total
            job.retry_due = int(due)
            job.retry_oldest_due_seconds = max(0, int((now - oldest).total_seconds())) if oldest else 0
        else:
            job.retry_exhausted = total

    for response in responses:
        response.error_count = counts[response.job_id]["error"]
        response.verified = counts[response.job_id]["safe"]
        response.unknown = counts[response.job_id]["unknown"]
        response.risky = counts[response.job_id]["risky"]
        response.invalid = counts[response.job_id]["unsafe"]


def _email_export_bucket(e: Email) -> str:
    return classify_email_bucket(e.status, e.disposable, e.role_based, e.catch_all)


# Import the sync processor
from models.models import JobResult
from tasks.bulk_processor import process_bulk_job_sync

router = APIRouter(tags=["Bulk"])
logger = get_logger(__name__)


def _read_file(content: bytes, filename: str) -> pd.DataFrame:
    """Read CSV or Excel file into DataFrame (delegates to the shared reader)."""
    try:
        return read_upload_file(content, filename)
    except FileReadError as exc:
        logger.error(f"File read error: {str(exc)}")
        raise HTTPException(status_code=400, detail=str(exc))


def _detect_email_column(df: pd.DataFrame) -> str:
    """Auto detect email column from DataFrame (shared utility)."""
    try:
        return detect_email_column(df)
    except ValueError as exc:
        logger.warning(f"Email column detection failed: {str(exc)}")
        raise HTTPException(status_code=400, detail=str(exc))


def _count_unique_and_duplicates(df: pd.DataFrame, email_col: str) -> tuple[list[str], int]:
    """Normalize + dedupe emails in a DataFrame column.

    Returns (unique_emails, duplicate_emails_removed). Shared logic between
    this endpoint's upfront count (for the immediate upload response) and
    tasks/bulk_processor.py's own recomputation when the background job
    actually runs (kept as two separate computations rather than one shared
    call across the process boundary — background task re-reads the file
    from disk/S3 independently, same as before this change)."""
    return unique_upload_emails(df, email_col)


def _split_preview(content, filename, expand=False):
    """Only split complete lists. Keep ambiguous values for manual review."""
    import re
    from validators.syntax_validator import validate_syntax
    try:
        header, column, rows = _sheet_rows(content, filename)
    except (ValueError, csv.Error) as exc:
        raise HTTPException(422, "Check the file header and email column.") from exc
    if any("@" in name for name in header):
        raise HTTPException(422, "Add a header above the first address.")
    target = io.BytesIO()
    stream = io.TextIOWrapper(target, encoding="utf-8", newline="")
    writer = csv.writer(stream)
    writer.writerow(header)
    original, expanded = set(), set()
    multiple = clean = skipped = addresses = cells = 0
    review = []
    examples = []
    for i, row in enumerate(rows, 2):
        if len(row) > len(header):
            raise HTTPException(422, f"Row {i} has extra columns. Quote cells containing commas.")
        value = str(row[column]).strip() if len(row) > column else ""
        parts = [value]
        if "@" not in value:
            skipped += 1
        else:
            original.add(canonical_email(value))
            cells += 1
            if value.count("@") > 1:
                multiple += 1
                tokens = [v for v in re.split(r"[,;/|\s]+", value) if v]
                if (len(tokens) == value.count("@") and
                        all(len(v) <= 255 and validate_syntax(v)[0] for v in tokens)):
                    parts = tokens
                    clean += 1
                    if len(examples) < 5:
                        examples.append({"row": i, "addresses": len(parts)})
                elif len(review) < 10:
                    review.append(i)
            addresses += len(parts)
            expanded.update(map(canonical_email, parts))
        if expand:
            for part in parts:
                copy = list(row)
                if len(parts) > 1:
                    copy[column] = part
                writer.writerow(copy)
                if target.tell() > MAX_FILE_SIZE_MB * 1024 * 1024:
                    raise HTTPException(413, "Expanded CSV exceeds the upload size limit.")
    if not original:
        raise HTTPException(422, "No addresses found in the email column.")
    if expand:
        stream.flush()
        if target.tell() > MAX_FILE_SIZE_MB * 1024 * 1024:
            raise HTTPException(413, "Expanded CSV exceeds the upload size limit.")
        return target.getvalue()
    return dict(supported=True, emailColumn=header[column], unique=len(original),
                duplicates=cells-len(original), skipped=skipped, multiple=multiple,
                splittable=clean, review=review, examples=examples,
                expandedUnique=len(expanded), expandedDuplicates=addresses-len(expanded))


@router.post("/bulk-preview")
async def preview_bulk(file: UploadFile = File(...)):
    name = sanitize_filename(file.filename or "")
    if not is_supported_filename(name):
        raise HTTPException(400, "Choose a CSV or Excel file.")
    content = await file.read(MAX_FILE_SIZE_MB * 1024 * 1024 + 1)
    if len(content) > MAX_FILE_SIZE_MB * 1024 * 1024:
        raise HTTPException(413, "File too large.")
    try:
        return await asyncio.to_thread(_split_preview, content, name)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(422, "Could not read the spreadsheet.") from exc


@router.post("/bulk-upload", response_model=BulkUploadResponse, status_code=status.HTTP_202_ACCEPTED)
async def bulk_upload(
    file: UploadFile = File(...),
    force_fresh: bool = False,
    db: AsyncSession = Depends(get_db),
    background_tasks: BackgroundTasks = BackgroundTasks(),
    split_multiple: bool = False,
):
    """Upload CSV or Excel file for bulk email verification.

    Args:
        force_fresh: If true, bypass TTL cache and force fresh DNS/SMTP checks for all emails
    """
    try:
        original_filename = file.filename or ""
        safe_filename = sanitize_filename(original_filename)
        filename_lower = safe_filename.lower()
        if not is_supported_filename(filename_lower):
            raise HTTPException(status_code=400, detail=f"Only {', '.join(SUPPORTED_EXTENSIONS)} files accepted.")

        content = await file.read(MAX_FILE_SIZE_MB * 1024 * 1024 + 1)
        if len(content) > MAX_FILE_SIZE_MB * 1024 * 1024:
            raise HTTPException(status_code=413, detail=f"File too large. Max {MAX_FILE_SIZE_MB} MB.")

        if split_multiple:
            content = await asyncio.to_thread(_split_preview, content, safe_filename, True)
            safe_filename = sanitize_filename(Path(safe_filename).stem[:120] + "-split.csv")
            original_filename = safe_filename

        # Read file
        df = await asyncio.to_thread(_read_file, content, safe_filename)

        if df.empty:
            raise HTTPException(status_code=400, detail="File is empty.")

        # Detect email column
        email_col = await asyncio.to_thread(_detect_email_column, df)

        # Count valid emails (normalise & deduplicate — mandatory bulk dedup)
        unique_emails, duplicate_emails_removed = await asyncio.to_thread(_count_unique_and_duplicates, df, email_col)
        if any(len(address) > 255 for address in unique_emails):
            raise HTTPException(422, "Email column contains a value longer than 255 characters. Check the selected column.")
        total = len(unique_emails)

        if total == 0:
            raise HTTPException(status_code=400, detail="No valid emails found in file.")

        job_id = str(uuid.uuid4())
        s3_key = f"local:{job_id}/{safe_filename}"

        # Upload to local storage (S3 optional)
        try:
            folder = upload_directory() / job_id
            await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread((folder / safe_filename).write_bytes, content)
            s3_key = f"local:{job_id}/{safe_filename}"
            logger.info("file_saved_local", path=s3_key)
        except OSError as e:
            logger.error(f"Failed to save file for job {job_id}: {str(e)}")
            raise HTTPException(status_code=500, detail=f"Failed to save uploaded file: {str(e)}")

        # Save job
        job = Job(
            job_id=job_id,
            file_name=original_filename,  # Store original for display/download
            s3_key=s3_key,
            status=JobStatus.processing,
            current_stage='uploading',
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

        # Bulk Upload Started notification — fired here (not inside the
        # background worker) so it fires exactly once per upload, right when
        # the job is actually queued/accepted.
        dup_note = f" ({duplicate_emails_removed} duplicate(s) skipped)" if duplicate_emails_removed else ""
        await async_create_notification(
            db,
            title="Bulk Upload Started",
            message=f'"{original_filename}" queued for verification — {total} email(s){dup_note}.',
            type=NotificationType.info,
            priority=NotificationPriority.low,
            metadata={
                "job_id": job_id,
                "file_name": original_filename,
                "total": total,
                "duplicate_emails_removed": duplicate_emails_removed,
            },
        )

        # Start processing the job in background using FastAPI BackgroundTasks
        logger.info("about_to_dispatch_bulk_job", job_id=job_id, email_col=email_col, force_fresh=force_fresh)
        background_tasks.add_task(process_bulk_job_sync, job_id, s3_key, email_col, force_fresh)
        logger.info("bulk_job_dispatched", job_id=job_id)

        return BulkUploadResponse(
            job_id=job_id,
            message="Job queued",
            total_emails=total,
            duplicate_emails_removed=duplicate_emails_removed,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Unexpected error in bulk_upload: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Internal server error: {str(e)}")


@router.get("/jobs", response_model=list[JobStatusResponse])
@cached_read(5)
async def list_jobs(offset: int = Query(0, ge=0), size: int = Query(500, ge=1, le=500), search: str = "", db: AsyncSession = Depends(get_db)):
    """
    Return all bulk upload jobs ordered by newest first.
    Used by the frontend to restore upload history after refresh/navigation.
    Limited to 500 jobs per page to prevent unbounded query growth.
    """
    try:
        stmt = select(Job)
        if search.strip():
            term = search.strip()
            stmt = stmt.where(Job.file_name.contains(term, autoescape=True) |
                              Job.job_id.startswith(term, autoescape=True))
        jobs = (
            await db.execute(
                stmt.order_by(desc(Job.created_at), desc(Job.job_id)).offset(offset).limit(size)
            )
        ).scalars().all()

        # Validate each job through JobStatusResponse and compute derived fields
        # (unique_emails, total_emails_seen, cache_hit_rate) same as get_job_status()
        validated_jobs = []
        for job in jobs:
            response = JobStatusResponse.model_validate(job)
            response.progress_percent = job_metrics.progress_percent(job.processed, job.total)
            response.unique_emails = job.total
            response.total_emails_seen = job.total + (job.duplicate_emails_removed or 0)
            response.cache_hit_rate = job_metrics.cache_hit_rate(job.reused_results, job.processed)
            validated_jobs.append(response)

        await _apply_live_job_bucket_counts(db, validated_jobs)
        return validated_jobs
    except Exception as e:
        logger.error(f"Error retrieving jobs: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to retrieve jobs: {str(e)}")


@router.get("/jobs/{job_id}", response_model=JobStatusResponse)
async def get_job_status(job_id: str, db: AsyncSession = Depends(get_db)):
    try:
        job = (await db.execute(select(Job).where(Job.job_id == job_id))).scalar_one_or_none()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found.")

        response = JobStatusResponse.model_validate(job)
        # unique_emails/total_emails_seen/cache_hit_rate are derived, not
        # stored columns — computed here from the stored counters.
        response.progress_percent = job_metrics.progress_percent(job.processed, job.total)
        response.unique_emails = job.total
        response.total_emails_seen = job.total + (job.duplicate_emails_removed or 0)
        response.cache_hit_rate = job_metrics.cache_hit_rate(job.reused_results, job.processed)
        await _apply_live_job_bucket_counts(db, [response])
        return response
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving job {job_id}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to retrieve job: {str(e)}")


@router.get("/jobs/{job_id}/retries")
async def retry_progress(job_id: str, db: AsyncSession = Depends(get_db)):
    from services.retry_progress import job_retry_progress
    if not await db.scalar(select(Job.id).where(Job.job_id == job_id)):
        raise HTTPException(404, "Job not found.")
    return await job_retry_progress(db, job_id)


@router.get("/jobs/{job_id}/activity")
async def job_activity(job_id: str, offset: int = Query(0, ge=0),
                       search: str = Query("", max_length=320),
                       db: AsyncSession = Depends(get_db), snapshot_id: int | None = None):
    from api.v1.endpoints.dashboard import _email_row

    job = await get_job_status(job_id, db)
    active = job.status in (JobStatus.pending, JobStatus.processing)
    checks = running_checks(job_id) if active else []
    # Processing records can still contain an earlier score used for cache lookup.
    query = select(Email).where(Email.job_id == job_id, Email.status != EmailStatus.processing)
    if job.started_at:
        query = query.where(Email.updated_at >= job.started_at)
    if search.strip():
        query = query.where(Email.email.contains(search.strip(), autoescape=True))
    query = query.order_by(Email.updated_at.desc(), Email.id.desc()).offset(offset).limit(21)
    rows = []
    anchor = snapshot_id
    if job.processed:
        snapshot = select(JobResult).where(JobResult.job_id == job_id)
        if search.strip():
            snapshot = snapshot.where(JobResult.email.contains(search.strip(), autoescape=True))
        if anchor is not None:
            snapshot = snapshot.where(JobResult.id <= anchor)
        saved = (await db.scalars(snapshot.order_by(JobResult.id.desc()).offset(offset).limit(21))).all()
        if saved or await db.scalar(select(JobResult.id).where(JobResult.job_id == job_id).limit(1)):
            if saved and anchor is None:
                anchor = saved[0].id
            rows = [entry.payload for entry in saved]
        else:
            rows = (await db.execute(query)).scalars().all()
    last = job.updated_at or job.started_at or job.created_at
    return {
        "job": job,
        "snapshot_id": anchor,
        "running": checks,
        "seconds_since_update": max(0, int((utc_now_naive() - last).total_seconds())) if last else None,
        "results": [_email_row(row) for row in rows[:20]],
        "has_more": len(rows) > 20,
    }


@router.post("/jobs/{job_id}/cancel", response_model=JobCancelResponse)
async def cancel_job(job_id: str, db: AsyncSession = Depends(get_db)):
    """
    Request graceful cancellation of a bulk job.

    This ONLY flips Job.cancel_requested — it does not itself stop anything.
    The background worker (tasks/bulk_processor.py) polls that flag between
    batches of in-flight verifications, stops submitting new work once it
    sees it, lets already-started verifications finish naturally (so their
    results are never lost or half-written), and then flips the job's
    `status` to 'cancelled' itself. Poll GET /jobs/{job_id} to observe that
    transition; this endpoint only confirms the request was accepted.

    Only jobs currently 'pending' or 'processing' can be cancelled — a
    completed/failed/already-cancelled job has nothing left to stop.

    BUGFIX: the success path below (job.cancel_requested = True, commit,
    return JobCancelResponse) was previously mis-indented INSIDE the guard
    `if job.status not in (...)` block. Since that block only ever runs
    when the job is NOT cancellable (and always raises before reaching that
    code), the success path was unreachable dead code — whenever a job WAS
    actually cancellable, the function fell through with no return value at
    all, which FastAPI then failed to validate against response_model=
    JobCancelResponse, surfacing as a 500 to the caller. The Cancel button
    in the UI never worked. Fixed by dedenting the success path to run
    after the guard clause, unconditionally on the non-error path.
    """
    job = (await db.execute(select(Job).where(Job.job_id == job_id))).scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")

    if job.status not in (JobStatus.pending, JobStatus.processing):
        raise HTTPException(
            status_code=409,
            detail=f"Job cannot be cancelled — current status is '{job.status.value}'.",
        )

    job.cancel_requested = True
    await db.commit()

    logger.info("job_cancel_requested", job_id=job_id)

    return JobCancelResponse(
        message="Cancellation requested. The job will stop after in-flight emails finish.",
        job_id=job_id,
        status=job.status.value,
    )


@router.post("/jobs/{job_id}/retry", response_model=BulkUploadResponse)
async def retry_job(
    job_id: str,
    db: AsyncSession = Depends(get_db),
    background_tasks: BackgroundTasks = BackgroundTasks(),
):
    """
    Retry a failed or pending bulk job.

    Resets the job to 'processing' status and re-queues it with the same
    file/parameters. Only jobs with status 'failed' or 'pending' can be retried.
    """
    job = (await db.execute(select(Job).where(Job.job_id == job_id))).scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")

    if job.status not in (JobStatus.failed, JobStatus.pending):
        raise HTTPException(
            status_code=409,
            detail=f"Job cannot be retried — current status is '{job.status.value}'. Only 'failed' or 'pending' jobs can be retried.",
        )

    # Store original params before reset
    original_s3_key = job.s3_key
    original_force_fresh = job.force_fresh
    # Detect email column from the stored file
    try:
        if original_s3_key.startswith("local:"):
            path_part = original_s3_key.replace("local:", "")
            job_id_part, filename = path_part.split("/", 1)
            filepath = local_upload_path(job_id_part, filename)
            with open(filepath, "rb") as f:
                raw = f.read()
        else:
            from services.s3_service import download_file_from_s3
            raw = download_file_from_s3(original_s3_key)
            # BUGFIX (minor, defensive): `filename` was previously only ever
            # assigned inside the `if original_s3_key.startswith("local:")`
            # branch above. When retrying a job stored on S3 (not local),
            # `filename` was undefined and `read_upload_file(raw, filename)`
            # below raised a NameError — silently swallowed by the except
            # clause and masked as a generic "email column detection
            # failed" fallback to email_col="email". Falls back to the
            # job's own stored file_name so S3-backed retries still detect
            # the real email column instead of silently guessing "email".
            filename = job.file_name
        df = read_upload_file(raw, filename)
        email_col = detect_email_column(df)
    except Exception as e:
        logger.warning(f"Failed to detect email column for job {job_id}: {str(e)}")
        email_col = "email"  # fallback

    # Reset job state
    job.status = JobStatus.processing
    job.current_stage = "processing"
    job.progress_percent = 0
    job.estimated_time_remaining = None
    job.started_at = None
    job.completed_at = None
    job.error_message = None
    job.error_details = None
    job.cancel_requested = False

    job.recovery_count = 0
    if await db.scalar(select(JobResult.id).where(JobResult.job_id == job_id).limit(1)):
        await db.commit()
        background_tasks.add_task(process_bulk_job_sync, job_id, original_s3_key, email_col, original_force_fresh)
        return BulkUploadResponse(job_id=job_id, message='Resuming saved upload', total_emails=job.total)
    # Legacy jobs lack checkpoints.
    job.processed = 0
    job.verified = 0
    job.invalid = 0
    job.risky = 0
    job.reused_results = 0
    job.newly_verified = 0
    job.dns_checks_saved = 0
    job.smtp_checks_saved = 0
    job.duplicate_emails_removed = 0

    await db.commit()

    # Re-queue the background job with original parameters
    logger.info("job_retry_dispatched", job_id=job_id, force_fresh=original_force_fresh, email_col=email_col)
    background_tasks.add_task(process_bulk_job_sync, job_id, original_s3_key, email_col, original_force_fresh)

    return BulkUploadResponse(
        job_id=job_id,
        message="Job retried",
        total_emails=job.total,
        duplicate_emails_removed=0,
    )


@router.delete("/jobs/{job_id}")
async def delete_job(
    job_id: str,
    db: AsyncSession = Depends(get_db)
):
    """Delete a job and all associated data."""
    try:
        # Get the job
        job = (await db.execute(select(Job).where(Job.job_id == job_id))).scalar_one_or_none()

        if not job:
            raise HTTPException(status_code=404, detail="Job not found")

        # Delete associated email records
        await db.execute(delete(Email).where(Email.job_id == job_id))

        # Delete the job itself
        await db.delete(job)
        await db.commit()

        # Delete uploaded file if it exists locally
        try:
            if job.s3_key.startswith("local:"):
                path_part = job.s3_key.replace("local:", "")
                job_id_part, filename = path_part.split("/", 1)
                filepath = local_upload_path(job_id_part, filename)
                try:
                    os.remove(filepath)
                except OSError as e:
                    if e.errno != 2:  # ENOENT - file not found
                        raise  # Re-raise if it's not a "file not found" error
                    # File doesn't exist, which is fine
        except Exception as e:
            logger.warning("could_not_delete_file", job_id=job_id, error=str(e))

        return {"message": "deleted", "job_id": job_id}
    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error(f"Error deleting job {job_id}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to delete job: {str(e)}")


def _original_sheet(s3_key, filename):
    if s3_key.startswith("local:"):
        folder, name = s3_key[len("local:"):].split("/", 1)
        content = local_upload_path(folder, name).read_bytes()
        filename = name
    else:
        from services.s3_service import download_file_from_s3
        content = download_file_from_s3(s3_key)
    return _sheet_rows(content, filename)


def _sheet_rows(content, filename):
    # Keep headers as data so blank and duplicate column names survive unchanged.
    if filename.lower().endswith(".csv"):
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("latin-1")
        rows = csv.reader(io.StringIO(text, newline=""))
    else:
        frame = pd.read_excel(io.BytesIO(content), header=None, dtype=str, keep_default_na=False)
        rows = frame.itertuples(index=False, name=None)
    header = next((list(row) for row in rows if row), None)
    if not header:
        raise ValueError("Missing upload header")
    sample = list(islice(rows, 30))
    # Positional column names avoid ambiguous lookups for repeated headers.
    preview = pd.DataFrame([list(row[:len(header)]) + [""] * max(0, len(header)-len(row))
                            for row in sample if row])
    if preview.empty:
        raise ValueError("No data rows")
    preview.columns = [f"{i}-{name}" for i, name in enumerate(header)]
    exact = next((i for i, name in enumerate(header) if name.strip().lower() == "email"), None)
    column = exact if exact is not None else preview.columns.get_loc(detect_email_column(preview))
    return header, column, chain(sample, rows)


# Only strip fields generated by previous verifier exports. A user's own
# ev_* columns (for example ev_reference) are ordinary source data.
_LEGACY_RESULT_FIELDS = {
    "ev_status", "ev_score", "ev_disposable", "ev_role_based", "ev_catch_all",
    "ev_mx_found", "ev_smtp_valid", "ev_verified_at", "ev_syntax_valid",
    "ev_domain_exists", "ev_spf_valid", "ev_dmarc_valid", "ev_smtp_outcome",
    "ev_smtp_response_code", "ev_sub_status", "ev_confidence", "ev_reason_code",
}


def _source_columns(header, sample):
    names = [str(label).strip().lower() for label in header]
    keep = [i for i, name in enumerate(names) if name not in _LEGACY_RESULT_FIELDS]
    # Recognize a re-upload of the two-column export without removing business
    # fields such as a sales Status or a lead Score.
    while len(keep) >= 2:
        a, b = keep[-2:]
        if names[a] not in {"score", "verification score"} or names[b] not in {"status", "verification status"}:
            break
        values = [(str(row[a]).strip(), str(row[b]).strip().lower()) for row in sample if b < len(row)]
        if not values or not all(
            (not score and not status) or
            (status in {"safe","unsafe","risky","unknown"} and (not score or
             (score.isdecimal() and len(score) <= 3 and int(score) <= 100)))
            for score, status in values
        ):
            break
        keep = keep[:-2]
    return keep


def _scored_csv(sheet, results, selected):
    header, column, rows = sheet
    sample = list(islice(rows, 50))
    keep = _source_columns(header, sample)
    existing = {str(header[i]).strip().lower() for i in keep}
    def extra(label):
        if label.lower() not in existing:
            return label
        name = "Verification " + label
        suffix = 2
        while name.lower() in existing:
            name = f"Verification {label} ({suffix})"
            suffix += 1
        return name

    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([*(header[i] for i in keep), extra("Score"), extra("Status")])
    for row in chain(sample, rows):
        address = canonical_email(row[column]) if column < len(row) else ""
        score, bucket = results.get(address, ("", ""))
        if selected != "all" and bucket != selected:
            continue
        writer.writerow([*(row[i] if i < len(row) else "" for i in keep), score, bucket.title()])
        if output.tell() >= 65536:
            yield output.getvalue()
            output.seek(0)
            output.truncate()
    yield output.getvalue()



def _restore_original(job_id, stored_name, content, known, total, duplicates):
    target = local_upload_path(job_id, stored_name)
    if target.exists():
        raise HTTPException(409, "Original file already exists.")
    frame = _read_file(content, stored_name)
    unique, skipped = _count_unique_and_duplicates(frame, _detect_email_column(frame))
    if len(unique) != total or skipped != duplicates or not set(map(canonical_email, known)).issubset(unique):
        raise HTTPException(422, "Addresses or duplicate counts do not match this upload.")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("xb") as stream:
            stream.write(content)
    except FileExistsError:
        raise HTTPException(409, "Original file already exists.")
    except OSError:
        target.unlink(missing_ok=True)
        raise


@router.post("/jobs/{job_id}/original")
async def restore_original(job_id: str, file: UploadFile = File(...), db: AsyncSession = Depends(get_db)):
    """Reconnect the user's source sheet without creating a verification job."""
    job = await db.scalar(select(Job).where(Job.job_id == job_id))
    if not job:
        raise HTTPException(404, "Upload not found.")
    if job.status != JobStatus.completed or not (job.s3_key or "").startswith(f"local:{job_id}/"):
        raise HTTPException(409, "Only completed local uploads can be restored.")
    name = job.s3_key.split("/", 1)[1]
    if sanitize_filename(file.filename or "") != name or not is_supported_filename(name.lower()):
        raise HTTPException(422, "Select the original file with the same filename.")
    content = await file.read(MAX_FILE_SIZE_MB * 1024 * 1024 + 1)
    if len(content) > MAX_FILE_SIZE_MB * 1024 * 1024:
        raise HTTPException(413, "File exceeds 50 MB.")
    known = set(await db.scalars(select(JobResult.email).where(JobResult.job_id == job_id)))
    if not known:
        known = set(await db.scalars(select(Email.email).where(Email.job_id == job_id)))
    await asyncio.to_thread(_restore_original, job_id, name, content, known, job.total,
                            job.duplicate_emails_removed or 0)
    return {"restored": True, "matched": len(known)}


def _available_sheet(results):
    return ["Email"], 0, iter((address,) for address in sorted(results))


@router.get("/jobs/{job_id}/export")
async def export_job_results(
    job_id: str,
    db: AsyncSession = Depends(get_db),
    filter_status: str = Query(default="all", alias="filter"),
    latest: bool = False,
):
    """Preserve original columns and row order, appending only Score and Status."""
    if filter_status not in VALID_EXPORT_FILTERS:
        raise HTTPException(422, "Invalid result filter")
    job = await db.scalar(select(Job).where(Job.job_id == job_id))
    if not job:
        raise HTTPException(404, "Job not found.")
    try:
        sheet = await asyncio.to_thread(_original_sheet, job.s3_key, job.file_name)
    except FileNotFoundError:
        sheet = None
    except Exception:
        logger.exception("original_upload_unreadable", job_id=job_id)
        raise HTTPException(422, "Could not read the original upload.")

    fields = select(Email.email, Email.score, Email.status, Email.disposable,
                    Email.role_based, Email.catch_all)
    results = {}

    def collect(records):
        for row in records:
            bucket = _email_export_bucket(row)
            if bucket in {"safe", "risky", "unsafe", "unknown"}:
                results[canonical_email(row.email)] = (None if bucket == "unknown" else row.score, bucket)

    snapshots = (await db.execute(select(JobResult.email, JobResult.bucket,
                                           JobResult.payload["score"].as_integer())
                                  .where(JobResult.job_id == job_id))).all()
    if snapshots:
        for address, bucket, score in snapshots:
            results[address] = (None if bucket == "unknown" else score, bucket)
    else:
        collect(await db.execute(fields.where(Email.job_id == job_id)))
    if latest and snapshots:
        # Membership always comes from this upload. Keep the saved result if a
        # later verification is still running or the address has been removed.
        members = select(JobResult.email).where(JobResult.job_id == job_id)
        live = select(Email.email, Email.score, Email.verdict).where(
            Email.email.in_(members), Email.status != EmailStatus.processing)
        if job.created_at:
            live = live.where((Email.job_id == job_id) | (Email.updated_at >= job.created_at))
        for address, score, bucket in (await db.execute(live)).all():
            key = canonical_email(address)
            if key in results:
                results[key] = (None if bucket in ("unknown", "error") else score, bucket)
    missing_file = sheet is None
    if missing_file:
        if not results:
            raise HTTPException(410, "No saved rows remain. Attach the original file to restore the sheet.")
        sheet = _available_sheet(results)
    # Email is unique across jobs. Later checks can move a result to a different
    # job. Only look up addresses present in this completed upload, in batches.
    if not snapshots and not missing_file and job.status == JobStatus.completed and len(results) < job.total:
        header, column, rows = sheet
        original = await asyncio.to_thread(list, rows)
        sheet = header, column, original
        missing = list({canonical_email(r[column]) for r in original
                        if column < len(r) and "@" in r[column]} - results.keys())
        for start in range(0, len(missing), 1000):
            stmt = fields.where(Email.email.in_(missing[start:start+1000]))
            if job.created_at:
                stmt = stmt.where(Email.verified_at >= job.created_at)
            collect(await db.execute(stmt))
    prefix = "" if filter_status == "all" else filter_status + "_"
    stem = Path(sanitize_filename(job.file_name or "upload")).stem
    kind = "results_only" if missing_file else "verified"
    if latest:
        prefix = "latest_" + prefix
    filename = quote(f"{prefix}{kind}_{stem}.csv", safe="")
    return StreamingResponse(
        _scored_csv(sheet, results, filter_status),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
                 "X-Original-Available": "no" if missing_file else "yes",
                 "X-Available-Results": str(len(results)), "X-Job-Total": str(job.total),
                 "Cache-Control": "no-store"},
    )
