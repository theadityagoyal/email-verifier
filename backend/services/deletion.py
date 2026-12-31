"""Delete live records within the authenticated workspace, preserving other uploads."""
import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager
from weakref import WeakValueDictionary

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from models.database import ApiSession
from sqlalchemy import delete, func, select, update

from models.models import Domain, Email, Job, JobResult, JobStatus, Notification, SmtpRetryQueue
from models.tenant import organization_id
from services import bulk_dns, job_counts
from services.dashboard_cache import drop_workspace_reads
from services.job_activity import running_checks
from utils.file_utils import local_upload_path, upload_directory
from utils.logging import get_logger

logger = get_logger(__name__)
_delete_locks = WeakValueDictionary()
_operations = {}


async def _run_delete(job_id, read_addresses):
    # A background operation must own its session after HTTP 202 is returned.
    try:
        async with ApiSession() as db:
            return await remove_upload(db, job_id, read_addresses)
    except HTTPException as exc:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    except Exception:
        logger.exception("upload_delete_failed", job_id=job_id)
        return JSONResponse({"detail": "Refresh upload history to check deletion."}, status_code=500)


def _expire(key, task):
    if _operations.get(key) is task:
        _operations.pop(key)


async def deletion_status(job_id, read_addresses=None, wait=8):
    # Single-worker app. Keep just the response for five minutes so a slow
    # legacy file scan can outlive the proxy timeout without repeating DELETE.
    key = (organization_id(), job_id)
    task = _operations.get(key)
    if read_addresses is not None and (task is None or task.done()):
        if any(org == key[0] and not item.done() for (org, _), item in _operations.items()):
            raise HTTPException(409, "Another upload is being deleted. Wait for it to finish.")
        task = _operations[key] = asyncio.create_task(_run_delete(job_id, read_addresses))
        loop = asyncio.get_running_loop()
        task.add_done_callback(lambda done: loop.call_later(300, _expire, key, done))
    if task is None:
        raise HTTPException(404, "Deletion status unavailable. Refresh upload history.")
    done, _ = await asyncio.wait([task], timeout=wait)
    if not done:
        return JSONResponse({"message": "deleting", "job_id": job_id}, status_code=202)
    return task.result()


async def finish_deletions():
    active = [task for task in _operations.values() if not task.done()]
    if active:
        await asyncio.gather(*active, return_exceptions=True)


def chunks(values):
    values = list(values)
    for start in range(0, len(values), 1000):
        yield values[start:start+1000]


async def prune_domains(db, domains):
    remaining = select(Email.id).where(
        Email.organization_id == Domain.organization_id, Email.domain == Domain.domain
    ).correlate(Domain).exists()
    for batch in chunks(domains):
        await db.execute(delete(Domain).where(Domain.domain.in_(batch), ~remaining)
                         .execution_options(synchronize_session=False))


def check_idle(job):
    if not job:
        raise HTTPException(404, "Upload not found.")
    if job.status in (JobStatus.processing, JobStatus.pending) or running_checks(job.job_id):
        raise HTTPException(409, "Cancel the upload and wait for active checks to finish first.")


def original_path(job):
    if not job.s3_key:
        return None
    if not job.s3_key.startswith(f"local:{job.job_id}/"):
        raise HTTPException(409, "This original requires separate storage cleanup. No changes made.")
    path = local_upload_path(job.job_id, job.s3_key.split("/", 1)[1])
    if (path.is_symlink() or path.parent.is_symlink() or
            path.resolve().parent.parent != upload_directory().resolve() or
            (path.exists() and not path.is_file())):
        raise HTTPException(409, "Cannot safely remove this original.")
    return path


def legacy_owners(files, candidates, read_addresses):
    owners = {}
    for other, key, filename in files:
        if not candidates:
            break
        try:
            addresses = read_addresses(key, filename)
        except Exception as exc:
            raise HTTPException(409, "Cannot check shared addresses. Restore the missing or unreadable original for " + other + " first.") from exc
        for address in candidates.intersection(addresses):
            owners[address] = other
            candidates.remove(address)
    return owners


async def find_owners(db, job_id, read_addresses):
    # Old uploads predate job_results. Never infer ownership from the latest
    # job_id alone. Release the connection while parsing their original files.
    candidates = set(await db.scalars(select(Email.email).where(Email.job_id == job_id)))
    if not candidates:
        return {}
    org = organization_id()
    linked = (select(Email.email).where(Email.organization_id == org, Email.job_id == job_id))
    owners = dict((await db.execute(select(JobResult.email, func.max(JobResult.job_id))
        .where(JobResult.job_id != job_id, JobResult.email.in_(linked))
        .group_by(JobResult.email))).all())
    candidates.difference_update(owners)
    saved = select(JobResult.id).where(JobResult.organization_id == org,
                                       JobResult.job_id == Job.job_id).exists()
    files = (await db.execute(select(Job.job_id, Job.s3_key, Job.file_name)
        .where(Job.job_id != job_id, Job.processed > 0, ~saved)
        .order_by(Job.created_at.desc()))).all()
    await db.rollback()
    owners.update(await asyncio.to_thread(legacy_owners, files, candidates, read_addresses))
    return owners


@asynccontextmanager
async def source_operation():
    """Serialize source restores and deletes within the workspace."""
    async with _delete_locks.setdefault(organization_id(), asyncio.Lock()):
        yield


async def remove_upload(db, job_id, read_addresses):
    # One API loop. Prevent a second delete from using a membership snapshot
    # taken before this delete transferred a shared address.
    async with source_operation():
        return await _remove_upload(db, job_id, read_addresses)


async def _remove_upload(db, job_id, read_addresses):
    query = select(Job).where(Job.job_id == job_id)
    check_idle(await db.scalar(query))
    owners = await find_owners(db, job_id, read_addresses)
    job = await db.scalar(query.with_for_update().execution_options(populate_existing=True))
    check_idle(job)
    path = original_path(job)
    grouped = defaultdict(list)
    for address, owner in owners.items():
        grouped[owner].append(address)
    if grouped:
        present = set(await db.scalars(select(Job.job_id).where(Job.job_id.in_(grouped.keys())).with_for_update()))
        if present != set(grouped):
            raise HTTPException(409, "Other uploads changed. Refresh and retry.")
    linked = Email.job_id == job_id
    kept = 0
    for owner, addresses in grouped.items():
        for batch in chunks(addresses):
            moved = await db.execute(update(Email).where(linked, Email.email.in_(batch))
                                     .values(job_id=owner, updated_at=Email.updated_at))
            kept += moved.rowcount
    domains = set(await db.scalars(select(Email.domain).where(linked, Email.domain.isnot(None)).distinct()))
    removed = await db.execute(delete(Email).where(linked))
    await db.execute(delete(SmtpRetryQueue).where(SmtpRetryQueue.job_id == job_id))
    await db.execute(delete(Notification).where(Notification.extra_data["job_id"].as_string() == job_id)
                     .execution_options(synchronize_session=False))
    await prune_domains(db, domains)
    await db.delete(job)  # Foreign keys cascade to checkpoints and deleted emails' feedback.
    await db.flush()
    # Keep the original readable through rollback, including a process crash.
    # Only unlink the exact file we inspected after durable SQL success.
    original = path.stat() if path is not None and path.exists() else None
    await db.commit()

    drop_workspace_reads()
    job_counts.forget_upload(job_id)
    bulk_dns.invalidate(job_id=job_id)
    cleanup_pending = False
    if original is not None:
        try:
            current = path.stat()
            if (path.is_symlink() or path.parent.is_symlink() or
                    (original.st_dev, original.st_ino, original.st_mtime_ns, original.st_size) !=
                    (current.st_dev, current.st_ino, current.st_mtime_ns, current.st_size)):
                raise OSError("Upload changed during deletion")
            path.unlink()
        except OSError:
            cleanup_pending = True
            logger.warning("original_cleanup_pending", job_id=job_id, reason="file_changed_or_unavailable")
        if not cleanup_pending:
            try:
                path.parent.rmdir()  # Only an empty upload directory.
            except OSError:
                pass
    return dict(message="deleted", job_id=job_id, emails_deleted=removed.rowcount,
                shared_kept=kept, cleanup_pending=cleanup_pending)
