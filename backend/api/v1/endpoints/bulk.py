import asyncio
from validators.syntax_validator import canonical_email
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, status, BackgroundTasks, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, desc, func, case
import io
import csv
from services.csv_export import csv_attachment, spreadsheet_cell
import pandas as pd

from models.database import get_db
from utils import job_metrics
from models.models import Job, SmtpRetryQueue, Email, EmailStatus, JobStatus, NotificationType, NotificationPriority
from schemas.schemas import JobStatusResponse, BulkUploadResponse, JobCancelResponse
from services.notification_service import async_create_notification
from utils.logging import get_logger
from utils.status_buckets import classify_email_bucket
from services.job_counts import job_bucket_counts
from utils.timezone import utc_now_naive
from services.job_activity import coordinating, running_checks
from services.dashboard_cache import cached_read
from utils.email_utils import detect_email_column, unique_upload_emails
from services.uploads import (MAX_FILE_SIZE_MB, accept, indexed_sheet as _sheet_rows,
                              original_sheet as _original_sheet, prepare, upload_slot)
from utils.file_utils import local_upload_path, read_upload_file, FileReadError, SUPPORTED_EXTENSIONS, is_supported_filename, sanitize_filename


_count_unique_and_duplicates = unique_upload_emails
VALID_EXPORT_FILTERS = {"all", "safe", "risky", "unsafe", "unknown"}


async def _apply_live_job_bucket_counts(db: AsyncSession, responses: list[JobStatusResponse]) -> None:
    """Prefer immutable export counts and report the current queue separately."""
    job_ids = {response.job_id for response in responses}
    if not job_ids:
        return

    counts = await job_bucket_counts(db, responses)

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
        buckets = counts[response.job_id]
        response.error_count = buckets.get("error", 0)
        response.verified = buckets.get("safe", 0)
        response.unknown = buckets.get("unknown", 0)
        response.risky = buckets.get("risky", 0)
        response.invalid = buckets.get("unsafe", 0)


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


def _split_preview(content, filename, expand=False):
    """Only split complete lists. Keep ambiguous values for manual review."""
    import re
    from validators.syntax_validator import validate_syntax
    try:
        header, column, rows = _sheet_rows(content, filename)
    except (ValueError, csv.Error) as exc:
        raise HTTPException(422, "Check the file header and email column.") from exc
    target = io.BytesIO()
    stream = io.TextIOWrapper(target, encoding="utf-8", newline="")
    writer = csv.writer(stream)
    writer.writerow(header)
    original, expanded = set(), set()
    multiple = clean = skipped = addresses = cells = 0
    review = []
    examples = []
    for i, row in enumerate(rows, 2):
        value = str(row[column]).strip() if len(row) > column else ""
        parts = [value]
        if "@" not in value:
            skipped += 1
        else:
            key = canonical_email(value)
            original.add(key)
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
            if len(parts) == 1:
                expanded.add(key)
            else:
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
    async with upload_slot():
        content = await file.read(MAX_FILE_SIZE_MB * 1024 * 1024 + 1)
        if len(content) > MAX_FILE_SIZE_MB * 1024 * 1024:
            raise HTTPException(413, "File too large.")
        try:
            return await asyncio.to_thread(_split_preview, content, name)
        except HTTPException:
            raise
        except FileReadError as exc:
            raise HTTPException(422, str(exc)) from exc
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

        async with upload_slot():
            content = await file.read(MAX_FILE_SIZE_MB * 1024 * 1024 + 1)
            if len(content) > MAX_FILE_SIZE_MB * 1024 * 1024:
                raise HTTPException(status_code=413, detail=f"File too large. Max {MAX_FILE_SIZE_MB} MB.")

            if split_multiple:
                try:
                    content = await asyncio.to_thread(_split_preview, content, safe_filename, True)
                except FileReadError as exc:
                    raise HTTPException(422, str(exc)) from exc
                safe_filename = sanitize_filename(Path(safe_filename).stem[:120] + "-split.csv")
                original_filename = safe_filename

            job_id, s3_key, prepared, exclusions = await accept(
                db, content, safe_filename, original_filename, force_fresh)
        del content
        total, duplicate_emails_removed = len(prepared[0]), prepared[1]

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
        background_tasks.add_task(process_bulk_job_sync, job_id, s3_key, None, force_fresh, prepared=prepared)
        logger.info("bulk_job_dispatched", job_id=job_id)

        return BulkUploadResponse(
            job_id=job_id,
            message="Job queued",
            suppressed=exclusions,
            total_emails=total,
            duplicate_emails_removed=duplicate_emails_removed,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Unexpected error in bulk_upload: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Could not queue the upload.")


def _job_status(job):
    response = JobStatusResponse.model_validate(job)
    response.progress_percent = job_metrics.progress_percent(job.processed, job.total)
    response.unique_emails = job.total
    response.total_emails_seen = job.total + (job.duplicate_emails_removed or 0)
    response.cache_hit_rate = job_metrics.cache_hit_rate(job.reused_results, job.processed)
    return response


@router.get("/jobs", response_model=list[JobStatusResponse])
@cached_read(5, scope="history")
async def list_jobs(offset: int = Query(0, ge=0), size: int = Query(500, ge=1, le=500), search: str = "", db: AsyncSession = Depends(get_db), ids: str = ""):
    """
    Return all bulk upload jobs ordered by newest first.
    Used by the frontend to restore upload history after refresh/navigation.
    Limited to 500 jobs per page to prevent unbounded query growth.
    """
    keys = ids.split(",") if ids else []
    if len(keys) > 40 or any(not key or len(key) > 64 for key in keys):
        raise HTTPException(422, "Choose up to 40 upload IDs.")
    try:
        stmt = select(Job)
        if keys:
            stmt = stmt.where(Job.job_id.in_(keys))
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
        validated_jobs = [_job_status(job) for job in jobs]
        await _apply_live_job_bucket_counts(db, validated_jobs)
        return validated_jobs
    except Exception as e:
        logger.error(f"Error retrieving jobs: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Could not retrieve jobs.")


@router.get("/jobs/{job_id}", response_model=JobStatusResponse)
async def get_job_status(job_id: str, db: AsyncSession = Depends(get_db)):
    try:
        job = (await db.execute(select(Job).where(Job.job_id == job_id))).scalar_one_or_none()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found.")

        response = _job_status(job)
        await _apply_live_job_bucket_counts(db, [response])
        return response
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving job {job_id}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Could not retrieve job.")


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
    from api.v1.endpoints.email_reports import _email_row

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
    job = (await db.execute(select(Job).where(Job.job_id == job_id).with_for_update())).scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")

    if coordinating(job_id):
        raise HTTPException(409, "Wait for the previous worker to finish.")
    if job.status not in (JobStatus.failed, JobStatus.pending):
        raise HTTPException(
            status_code=409,
            detail=f"Job cannot be retried — current status is '{job.status.value}'. Only 'failed' or 'pending' jobs can be retried.",
        )

    original_s3_key = job.s3_key
    original_force_fresh = job.force_fresh

    # The worker already reads the original and detects its column. Never
    # download or parse a second copy on the request's event loop.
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
        background_tasks.add_task(process_bulk_job_sync, job_id, original_s3_key, None, original_force_fresh)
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
    logger.info("job_retry_dispatched", job_id=job_id, force_fresh=original_force_fresh)
    background_tasks.add_task(process_bulk_job_sync, job_id, original_s3_key, None, original_force_fresh)

    return BulkUploadResponse(
        job_id=job_id,
        message="Job retried",
        total_emails=job.total,
        duplicate_emails_removed=0,
    )


@router.delete("/jobs/{job_id}")
async def delete_job(
    job_id: str,
    db: AsyncSession = Depends(get_db),
    allow_pending: bool = False,
):
    from services.deletion import deletion_status, remove_upload
    from api.v1.endpoints.email_reports import _upload_addresses
    if allow_pending:
        return await deletion_status(job_id, _upload_addresses)
    return await remove_upload(db, job_id, _upload_addresses)


@router.get("/jobs/{job_id}/deletion")
async def get_deletion_status(job_id: str):
    from services.deletion import deletion_status
    return await deletion_status(job_id)




# Only strip fields generated by previous verifier exports. A user's own
# ev_* columns (for example ev_reference) are ordinary source data.
_LEGACY_RESULT_FIELDS = {
    "ev_status", "ev_score", "ev_disposable", "ev_role_based", "ev_catch_all",
    "ev_mx_found", "ev_smtp_valid", "ev_verified_at", "ev_syntax_valid",
    "ev_domain_exists", "ev_spf_valid", "ev_dmarc_valid", "ev_smtp_outcome",
    "ev_smtp_response_code", "ev_sub_status", "ev_confidence", "ev_reason_code",
}


def _source_columns(header, rows, column):
    names = [str(label).strip().lower() for label in header]
    keep = [i for i, name in enumerate(names) if name not in _LEGACY_RESULT_FIELDS]
    # Inspect every trailing result pair in one pass. A business field
    # invalidates that pair and all pairs to its left, even on the last row.
    pairs = []
    for end in range(len(keep), 1, -2):
        a, b = keep[end-2:end]
        if names[a] not in {"score", "verification score"} or names[b] not in {"status", "verification status"}:
            break
        pairs.append((a, b))
    if not pairs:
        return keep

    found = [False] * len(pairs)
    valid = len(pairs)
    for row in rows:
        for i in range(valid):
            a, b = pairs[i]
            score = str(row[a]).strip() if a < len(row) else ""
            status = str(row[b]).strip().lower() if b < len(row) else ""
            if not score and not status and (column >= len(row) or "@" not in str(row[column])):
                continue
            if (status not in {"safe", "unsafe", "risky", "unknown", "error"} or
                    (score and not (score.isdecimal() and len(score) <= 3 and int(score) <= 100))):
                valid = i
                break
            found[i] = True
        if not valid:
            return keep
    for i in range(valid):
        if not found[i]:
            valid = i
            break
    return keep[:len(keep) - valid * 2]


def _scored_csv(sheet, results, selected):
    header, column, rows = sheet
    keep = _source_columns(header, rows, column)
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
    writer.writerow([*(spreadsheet_cell(header[i]) for i in keep), extra("Score"), extra("Status")])
    for row in rows:
        address = canonical_email(row[column]) if column < len(row) else ""
        score, bucket = results.get(address, ("", ""))
        if selected != "all" and bucket != selected:
            continue
        writer.writerow([*(spreadsheet_cell(row[i]) if i < len(row) else "" for i in keep), score, bucket.title()])
        if output.tell() >= 65536:
            yield output.getvalue()
            output.seek(0)
            output.truncate()
    yield output.getvalue()



def _restore_original(job_id, stored_name, content, known, total, duplicates):
    target = local_upload_path(job_id, stored_name)
    if target.parent.is_symlink() or target.is_symlink() or target.exists():
        raise HTTPException(409, "Original file already exists.")
    unique, skipped = prepare(content, stored_name)
    if len(unique) != total or skipped != duplicates or not set(map(canonical_email, known)).issubset(unique):
        raise HTTPException(422, "Addresses or duplicate counts do not match this upload.")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        output = target.open("xb")
    except FileExistsError as exc:
        raise HTTPException(409, "Original file already exists.") from exc
    try:
        with output:
            output.write(content)
    except OSError:
        target.unlink(missing_ok=True)
        raise


@router.post("/jobs/{job_id}/original")
async def restore_original(job_id: str, file: UploadFile = File(...), db: AsyncSession = Depends(get_db)):
    """Reconnect the user's source sheet without creating a verification job."""
    from services.deletion import source_operation
    async with upload_slot(), source_operation():
        job = await db.scalar(select(Job).where(Job.job_id == job_id))
        if not job:
            raise HTTPException(404, "Upload not found.")
        if job.status != JobStatus.completed or not (job.s3_key or "").startswith(f"local:{job_id}/"):
            raise HTTPException(409, "Only completed local uploads can be restored.")
        name = job.s3_key.split("/", 1)[1]
        if sanitize_filename(file.filename or "") != name or not is_supported_filename(name.lower()):
            raise HTTPException(422, "Select the original file with the same filename.")
        await db.close()
        content = await file.read(MAX_FILE_SIZE_MB * 1024 * 1024 + 1)
        if len(content) > MAX_FILE_SIZE_MB * 1024 * 1024:
            raise HTTPException(413, "File exceeds 50 MB.")
        known = set(await db.scalars(select(JobResult.email).where(JobResult.job_id == job_id)))
        if not known:
            known = set(await db.scalars(select(Email.email).where(Email.job_id == job_id)))
        await db.close()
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
        await db.close()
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

    statement = select(JobResult.email, JobResult.bucket, JobResult.payload["score"].as_integer()).where(
        JobResult.job_id == job_id)
    stream = await db.stream(statement.execution_options(yield_per=1000))
    try:
        async for batch in stream.partitions(1000):
            for address, bucket, score in batch:
                results[address] = (score if bucket in {"safe", "risky", "unsafe"} else None, bucket)
    finally:
        await stream.close()
    snapshots = bool(results)
    if not snapshots:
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
        _, column, rows = sheet

        def missing_addresses():
            return list({canonical_email(r[column]) for r in rows
                         if column < len(r) and "@" in r[column]} - results.keys())

        await db.close()
        missing = await asyncio.to_thread(missing_addresses)
        for start in range(0, len(missing), 1000):
            stmt = fields.where(Email.email.in_(missing[start:start+1000]))
            if job.created_at:
                stmt = stmt.where(Email.verified_at >= job.created_at)
            collect(await db.execute(stmt))
    if filter_status == "safe":
        from services.controls import export_policy
        candidates = [key for key, (_, result) in results.items() if result == "safe"]
        allowed = set()
        for start in range(0, len(candidates), 1000):
            stmt = select(Email.email).where(Email.email.in_(candidates[start:start+1000]))
            allowed.update((await db.scalars(export_policy(stmt, "safe", None))).all())
        results = {key: value for key, value in results.items() if key in allowed}
    prefix = "" if filter_status == "all" else filter_status + "_"
    stem = Path(sanitize_filename(job.file_name or "upload")).stem
    kind = "results_only" if missing_file else "verified"
    if latest:
        prefix = "latest_" + prefix
    await db.close()
    filename = f"{prefix}{kind}_{stem}.csv"
    return StreamingResponse(
        _scored_csv(sheet, results, filter_status),
        media_type="text/csv",
        headers={"Content-Disposition": csv_attachment(filename),
                 "X-Original-Available": "no" if missing_file else "yes",
                 "X-Available-Results": str(len(results)), "X-Job-Total": str(job.total),
                 "Cache-Control": "no-store"},
    )
