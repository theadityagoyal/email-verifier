"""Checkpoint a result inside the verification transaction."""
from sqlalchemy import select

from models.models import Job, JobStatus, JobResult
from utils import job_metrics
from utils.status_buckets import classify_email_bucket
from utils.timezone import utc_now_naive


def _update_job_counter(db, job_id, result):
    """Serialize checkpoints per job. Retried commits cannot increment twice."""
    job = db.scalar(select(Job).where(Job.job_id == job_id).with_for_update())
    if job is None:
        raise RuntimeError("Missing bulk job")
    if db.scalar(select(JobResult.id).where(JobResult.job_id == job_id,
                                            JobResult.email == result.email).with_for_update()):
        return
    if job.status != JobStatus.processing or job.processed >= job.total:
        raise RuntimeError("Inactive bulk job")
    db.add(JobResult(job_id=job_id, email=result.email, bucket=result.result,
                     payload=result.model_dump(mode="json")))
    db.flush()
    status = result.status
    now = utc_now_naive()

    bucket = classify_email_bucket(
        status,
        disposable=result.disposable,
        role_based=result.role_based,
        catch_all=result.catch_all,
    )

    verified_inc = 1 if bucket == "safe" else 0
    risky_inc = 1 if bucket == "risky" else 0
    invalid_inc = 1 if bucket == "unsafe" else 0

    reused_inc, dns_saved_inc, smtp_saved_inc = job_metrics.check_reuse(result)
    newly_verified_inc = int(bucket in {"safe", "risky", "unsafe"} and not reused_inc)

    job.processed += 1
    job.verified += verified_inc
    job.invalid += invalid_inc
    job.risky += risky_inc
    job.reused_results += reused_inc
    job.newly_verified += newly_verified_inc
    job.dns_checks_saved += dns_saved_inc
    job.smtp_checks_saved += smtp_saved_inc

    job.progress_percent = job_metrics.progress_percent(job.processed, job.total)
    job.current_stage = "processing"
    job.estimated_time_remaining = None
    remaining = job.total - job.processed
    if remaining == 0 and not job.cancel_requested:
        # Complete in the checkpoint transaction, even if the coordinator dies.
        job.current_stage = "completed"
        job.status = JobStatus.completed
        job.completed_at = job.completed_at or now
    elif job.started_at:
        elapsed = (now - job.started_at).total_seconds()
        if elapsed > 0:
            job.estimated_time_remaining = int(remaining * elapsed / job.processed)
