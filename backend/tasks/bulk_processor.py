"""
Sync-compatible bulk processor using ThreadPoolExecutor.
Replaces Celery-based processing for simpler SaaS integration.

FIX (2026-07-25 — "Lost connection to MySQL server during query" crashing
whole bulk jobs after 20-30+ min):

Root cause: process_bulk_job_sync() used to open ONE SyncSessionLocal()
session at the top and keep it alive for the ENTIRE job duration (can be
30+ min for large files). That session touched the DB only a few times
(load job, set totals) then sat mostly idle while the ThreadPoolExecutor
loop ran. MySQL/network killed the idle connection during that long idle
window. The next attribute access after commit (default
expire_on_commit=True on SyncSessionLocal) fired an implicit re-SELECT on
that dead connection and crashed — marking the whole job "Failed" even
though every email had already verified and persisted successfully
(each email's own result is saved via its own short-lived session inside
verify_single_email_sync / email_service.py, completely independent of
this outer `db` session).

Fix, two parts:
  1. models/database.py: SyncSessionLocal now expire_on_commit=False —
     stops the implicit re-SELECT after commit.
  2. THIS FILE: no single long-held `db` session anymore. Every DB
     touchpoint (load job, set processing, set totals, finalize
     cancelled/completed/failed) opens its OWN short-lived session via
     _run_with_retry(), which retries up to 3x with a fresh session on a
     transient "lost connection"/"server has gone away" error. Per-email
     work (verify_single_email_sync, _update_job_counter) already used its
     own short-lived session per call — unchanged, was never the problem.
"""
import asyncio
from contextvars import copy_context
import time

from sqlalchemy import select
from sqlalchemy.exc import OperationalError, DBAPIError

from models.database import SyncSessionLocal
from utils import job_metrics
from models.models import Job, JobStatus, NotificationType, NotificationPriority
from services.email_service import verify_email
from services.job_activity import coordinate_once, track_verification
from models.models import JobResult
from services.notification_service import sync_create_notification
from services.uploads import prepare, original_content
from utils.file_utils import FileReadError
from utils.logging import get_logger
from services.job_checkpoint import _update_job_counter as _update_job_counter
from utils.executor import get_executor, init_executor, worker_loop
from utils.timezone import utc_now_naive

logger = get_logger(__name__)

# How many completed emails between each check of Job.cancel_requested.
# This is a CEILING, not a fixed value — see _cancel_check_interval_for()
# below, which scales it down for small jobs. A fixed interval of 10 means
# a job with e.g. 5 emails never hits a mid-flight cancel checkpoint before
# `as_completed` finishes on its own — Cancel silently does nothing on it.
CANCEL_CHECK_INTERVAL = 10


def _cancel_check_interval_for(total: int) -> int:
    """Scale the cancel-check interval down for small jobs so Cancel is
    actually observed mid-flight, while keeping large jobs at the original
    (DB-load-friendly) interval of CANCEL_CHECK_INTERVAL."""
    if total <= 0:
        return CANCEL_CHECK_INTERVAL
    return max(1, min(CANCEL_CHECK_INTERVAL, total // 4 or 1))


MAX_DB_RETRIES = 3
DB_RETRY_DELAY_SECONDS = 1


def _is_transient_disconnect(exc: Exception) -> bool:
    """Best-effort check: was this a 'connection died on us' error (worth
    retrying with a fresh session) vs a real query/logic error (not worth
    retrying, would just fail again identically)."""
    if getattr(exc, "connection_invalidated", False):
        return True
    text = str(exc).lower()
    return "lost connection" in text or "server has gone away" in text or "broken pipe" in text


def _run_with_retry(fn, *args, **kwargs):
    """
    Run fn(db, *args, **kwargs) using a FRESH short-lived SyncSessionLocal
    for every attempt. Retries up to MAX_DB_RETRIES times if the DB
    connection was transiently lost (idle timeout, network blip) — never
    retries on a genuine query error.

    This — plus expire_on_commit=False on SyncSessionLocal — is what
    actually fixes the "job marked Failed after 30 min even though all
    1000 emails verified fine" bug: no session is ever held open across
    the whole job anymore, so there's nothing to go stale.
    """
    last_exc = None
    for attempt in range(1, MAX_DB_RETRIES + 1):
        db = SyncSessionLocal()
        try:
            result = fn(db, *args, **kwargs)
            return result
        except (OperationalError, DBAPIError) as exc:
            db.rollback()
            last_exc = exc
            if not _is_transient_disconnect(exc) or attempt == MAX_DB_RETRIES:
                raise
            logger.warning(
                "db_transient_disconnect_retry",
                attempt=attempt,
                max_attempts=MAX_DB_RETRIES,
                error=str(exc),
            )
            time.sleep(DB_RETRY_DELAY_SECONDS * attempt)
            continue
        finally:
            db.close()
    if last_exc:
        raise last_exc


def _is_cancel_requested(job_id: str) -> bool:
    """Fresh, isolated read of Job.cancel_requested, with retry-on-disconnect."""
    def _query(db, job_id):
        value = db.execute(
            select(Job.cancel_requested).where(Job.job_id == job_id)
        ).scalar_one_or_none()
        return bool(value)

    try:
        return _run_with_retry(_query, job_id)
    except Exception as exc:
        logger.warning("cancel_flag_check_failed", job_id=job_id, error=str(exc))
        return False


@track_verification
def verify_single_email_sync(email: str, job_id: str | None = None, force_fresh: bool = False):
    """Verification saves the result and its progress in one transaction."""
    loop = worker_loop()
    async def bounded_check():
        # A stalled worker must finish before the watchdog declares the job orphaned.
        async with asyncio.timeout(180):
            return await verify_email(email, job_id=job_id, force_fresh=force_fresh)
    loop.run_until_complete(bounded_check())


@coordinate_once
def process_bulk_job_sync(job_id: str, s3_key: str, email_col: str | None = None, force_fresh: bool = False, *, prepared=None) -> None:
    """
    Process bulk job using ThreadPoolExecutor (synchronous, no Celery).
    This runs in a background thread pool worker thread from BackgroundTasks.

    FIX: no single DB session lives across the whole job anymore. Every
    touchpoint below opens its own short-lived session via _run_with_retry.

    Args:
        job_id: The unique identifier for the job
        s3_key: The S3 key (or local path indicator) of the file to process
        email_col: The selected column, or None to detect it on resume
        force_fresh: If True, bypass TTL cache and force fresh DNS/SMTP checks
    """
    logger.info("process_bulk_job_sync_started", job_id=job_id)

    # ── Step 1: load job, flip to processing ────────────────────────────
    def _load_and_mark_processing(db, job_id):
        job = db.scalar(select(Job).where(Job.job_id == job_id).with_for_update())
        if not job or job.status not in (JobStatus.processing, JobStatus.pending):
            return None
        if job.cancel_requested:
            job.status = JobStatus.cancelled
            job.current_stage = "cancelled"
            job.completed_at = utc_now_naive()
            db.commit()
            return None
        job.status = JobStatus.processing
        job.started_at = utc_now_naive()
        db.commit()
        return {
            "file_name": job.file_name,
            "force_fresh": job.force_fresh,
        }

    try:
        job_info = _run_with_retry(_load_and_mark_processing, job_id)
    except Exception as exc:
        logger.error("bulk_job_initial_load_failed", job_id=job_id, error=str(exc), exc_info=True)
        return

    if not job_info:
        logger.error("job_not_found", job_id=job_id)
        return

    try:
        # ── Load file ────────────────────────────────────────────────────
        if prepared is None:
            prepared = prepare(*original_content(s3_key, job_info["file_name"]))
        emails, duplicate_emails_removed = prepared
        del prepared

        def _set_totals(db, job_id, total, duplicate_emails_removed):
            job = db.execute(select(Job).where(Job.job_id == job_id)).scalar_one_or_none()
            if not job:
                return set()
            if job.total and job.total != total:
                raise RuntimeError("Source address count differs from the accepted upload.")
            job.total = total
            job.duplicate_emails_removed = duplicate_emails_removed
            saved = set(db.scalars(select(JobResult.email).where(JobResult.job_id == job_id)))
            if len(saved) != job.processed or (saved and not saved.issubset(emails)):
                raise RuntimeError("Checkpoint mismatch. Upload the original file as a new job.")
            db.commit()
            return saved

        saved = _run_with_retry(_set_totals, job_id, len(emails), duplicate_emails_removed)
        if saved:
            emails = [address for address in emails if address not in saved]
            saved.clear()

        logger.info(
            "bulk_job_processing",
            job_id=job_id,
            count=len(emails),
            duplicate_emails_removed=duplicate_emails_removed,
        )

        # ── Process emails in parallel using ThreadPoolExecutor ─────────
        try:
            executor = get_executor()
        except RuntimeError:
            logger.warning("Executor not initialized, initializing now")
            executor = init_executor()

        from concurrent.futures import wait, FIRST_COMPLETED

        job_force_fresh = job_info["force_fresh"] if job_info["force_fresh"] is not None else force_fresh
        remaining = iter(emails)
        futures = {}

        def refill():
            while len(futures) < 2 * executor._max_workers:
                email = next(remaining, None)
                if email is None:
                    break
                future = executor.submit(copy_context().run, verify_single_email_sync, email, job_id, force_fresh=job_force_fresh)
                futures[future] = email

        refill()

        # ── Cooperative cancellation ─────────────────────────────────────
        # NOTE: this loop touches NO shared long-lived `db` session — every
        # email's own persistence + counter update happens inside
        # verify_single_email_sync via its own short-lived sessions. This
        # loop can safely run for 30+ minutes with zero idle DB connections
        # sitting around to go stale.
        cancelled = False
        completed_count = 0
        # Scaled down for small jobs — see _cancel_check_interval_for().
        cancel_check_interval = _cancel_check_interval_for(len(emails))

        while futures:
            done, _ = wait(futures, return_when=FIRST_COMPLETED)
            for future in done:
                email = futures.pop(future)
                try:
                    future.result()
                except Exception as e:
                    logger.error("email_verification_failed", email=email, error=str(e), exc_info=True)
                completed_count += 1
                if not cancelled and completed_count % cancel_check_interval == 0:
                    cancelled = _is_cancel_requested(job_id)
            if cancelled:
                for pending in list(futures):
                    if pending.cancel():
                        futures.pop(pending)
            else:
                refill()

        # Step 3: finalize — cancelled ─────────────────────────────────
        if cancelled or _is_cancel_requested(job_id):
            def _finalize_cancelled(db, job_id):
                job = db.execute(select(Job).where(Job.job_id == job_id).with_for_update()).scalar_one_or_none()
                if not job or job.status != JobStatus.processing:
                    return None
                job.status = JobStatus.cancelled
                job.completed_at = utc_now_naive()
                job.current_stage = 'cancelled'
                db.commit()
                return {
                    "file_name": job.file_name,
                    "processed": job.processed,
                    "total": job.total,
                }

            job_snapshot = _run_with_retry(_finalize_cancelled, job_id)

            if job_snapshot:
                logger.info(
                    "bulk_job_cancelled",
                    job_id=job_id,
                    processed=job_snapshot["processed"],
                    total=job_snapshot["total"],
                )

                def _notify_cancelled(db, job_snapshot):
                    sync_create_notification(
                        db,
                        title="Bulk Upload Cancelled",
                        message=(
                            f'"{job_snapshot["file_name"]}" was cancelled after processing '
                            f'{job_snapshot["processed"]}/{job_snapshot["total"]} emails.'
                        ),
                        type=NotificationType.warning,
                        priority=NotificationPriority.medium,
                        metadata={
                            "job_id": job_id,
                            "file_name": job_snapshot["file_name"],
                            "processed": job_snapshot["processed"],
                            "total": job_snapshot["total"],
                        },
                    )

                try:
                    _run_with_retry(_notify_cancelled, job_snapshot)
                except Exception as exc:
                    logger.warning("bulk_job_cancel_notification_failed", job_id=job_id, error=str(exc))
            return

        # ── Step 4: finalize — completed ──────────────────────────────────
        def _finalize_completed(db, job_id):
            job = db.execute(select(Job).where(Job.job_id == job_id).with_for_update()).scalar_one_or_none()
            if not job or job.status not in (JobStatus.processing, JobStatus.completed):
                return None
            if job.cancel_requested:
                job.status = JobStatus.cancelled
                job.current_stage = "cancelled"
                job.completed_at = utc_now_naive()
                db.commit()
                return None
            if job.total <= 0 or job.processed != job.total:
                raise RuntimeError(f"Only {job.processed} of {job.total} addresses were processed. Retry the upload.")
            job.status = JobStatus.completed
            job.completed_at = utc_now_naive()
            job.estimated_time_remaining = None
            job.current_stage = 'completed'
            job.progress_percent = 100
            db.commit()
            return {
                "file_name": job.file_name,
                "total": job.total,
                "verified": job.verified,
                "risky": job.risky,
                "invalid": job.invalid,
                "duplicate_emails_removed": job.duplicate_emails_removed,
                "reused_results": job.reused_results,
                "newly_verified": job.newly_verified,
                "dns_checks_saved": job.dns_checks_saved,
                "smtp_checks_saved": job.smtp_checks_saved,
            }

        job_snapshot = _run_with_retry(_finalize_completed, job_id)

        if job_snapshot:
            logger.info(
                "bulk_job_completed",
                job_id=job_id,
                total=len(emails),
                reused_results=job_snapshot["reused_results"],
                newly_verified=job_snapshot["newly_verified"],
                dns_checks_saved=job_snapshot["dns_checks_saved"],
                smtp_checks_saved=job_snapshot["smtp_checks_saved"],
            )

            cache_hit_rate = job_metrics.cache_hit_rate(job_snapshot["reused_results"], job_snapshot["total"])

            def _notify_completed(db, job_snapshot, cache_hit_rate):
                sync_create_notification(
                    db,
                    title="Bulk Upload Completed",
                    message=(
                        f'"{job_snapshot["file_name"]}" finished — {job_snapshot["verified"]} safe, '
                        f'{job_snapshot["risky"]} risky, {job_snapshot["invalid"]} unsafe out of {job_snapshot["total"]} '
                        f'({job_snapshot["reused_results"]} reused, {cache_hit_rate}% cache hit rate).'
                    ),
                    type=NotificationType.success,
                    priority=NotificationPriority.medium,
                    metadata={
                        "job_id": job_id,
                        "file_name": job_snapshot["file_name"],
                        "total": job_snapshot["total"],
                        "verified": job_snapshot["verified"],
                        "risky": job_snapshot["risky"],
                        "invalid": job_snapshot["invalid"],
                        "duplicate_emails_removed": job_snapshot["duplicate_emails_removed"],
                        "reused_results": job_snapshot["reused_results"],
                        "newly_verified": job_snapshot["newly_verified"],
                        "dns_checks_saved": job_snapshot["dns_checks_saved"],
                        "smtp_checks_saved": job_snapshot["smtp_checks_saved"],
                        "cache_hit_rate": cache_hit_rate,
                    },
                )

            try:
                _run_with_retry(_notify_completed, job_snapshot, cache_hit_rate)
            except Exception as exc:
                logger.warning("bulk_job_complete_notification_failed", job_id=job_id, error=str(exc))

    except Exception as exc:
        message = ("Could not read the uploaded file. Check the file format and retry."
                   if isinstance(exc, FileReadError) else "Processing interrupted. Retry the upload.")
        logger.error("bulk_job_error", job_id=job_id, error_type=type(exc).__name__)

        def fail_job(db, job_id, error_type):
            job = db.scalar(select(Job).where(Job.job_id == job_id).with_for_update())
            if not job or job.status != JobStatus.processing:
                return
            job.status = JobStatus.failed
            job.completed_at = utc_now_naive()
            job.current_stage = "failed"
            job.estimated_time_remaining = None
            job.error_message = message
            job.error_details = {"type": error_type}
            db.commit()
            sync_create_notification(
                db, title="Bulk Upload Failed", message=f'"{job.file_name}" failed. {message}',
                type=NotificationType.error, priority=NotificationPriority.high,
                metadata={"job_id": job_id, "file_name": job.file_name, "error": message},
            )

        try:
            _run_with_retry(fail_job, job_id, type(exc).__name__)
        except Exception:
            logger.exception("bulk_job_fail_state_write_failed", job_id=job_id)
        if not isinstance(exc, FileReadError):
            raise
