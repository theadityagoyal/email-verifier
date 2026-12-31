"""Admission, source replay and atomic billing for both upload APIs."""
import asyncio
from contextlib import asynccontextmanager
from threading import BoundedSemaphore
from uuid import uuid4

from fastapi import HTTPException

from models.models import Job, JobStatus
from services import controls
from utils.email_utils import email_column_index
from utils.file_utils import FileReadError, local_upload_path, sheet_rows
from utils.logging import get_logger
from utils.timezone import utc_now_naive
from validators.syntax_validator import canonical_email

logger = get_logger(__name__)
MAX_FILE_SIZE_MB = 50
_slots = BoundedSemaphore(2)


@asynccontextmanager
async def upload_slot():
    # Check before reading the whole spooled upload into memory. Never block ASGI.
    if not _slots.acquire(blocking=False):
        raise HTTPException(503, "Upload processing busy. Retry shortly.", headers={"Retry-After": "2"})
    try:
        yield
    finally:
        _slots.release()


def indexed_sheet(content, filename):
    rows = sheet_rows(content, filename)
    return rows.header, email_column_index(rows.header, rows), rows


def original_content(key, filename):
    if key.startswith("local:"):
        folder, name = key[6:].split("/", 1)
        return local_upload_path(folder, name).read_bytes(), name
    from services.s3_service import download_file_from_s3
    return download_file_from_s3(key), filename


def original_sheet(key, filename):
    return indexed_sheet(*original_content(key, filename))


def prepare(content, filename, *, external=False):
    """Retain only the ordered unique keys, including reportable malformed ones."""
    def reject(code, message):
        return HTTPException(400, {"code": code, "message": message.rstrip(".")} if external else message)

    seen = {}
    count = 0
    try:
        rows = sheet_rows(content, filename)
        if not any(row for row in rows):
            raise reject("empty_file", "File is empty.")
        column = email_column_index(rows.header, rows)
        for row in rows:
            if column < len(row) and "@" in row[column]:
                address = canonical_email(row[column])
                if len(address) > 255:
                    raise HTTPException(422, "Email column contains a value longer than 255 characters. Check the selected column.")
                seen[address] = None
                count += 1
    except FileReadError as exc:
        raise reject("file_read_error", str(exc)) from exc
    except ValueError as exc:
        raise reject("no_email_column", str(exc)) from exc
    if not count:
        raise reject("no_valid_emails", "No valid emails found in file.")
    return list(seen), count - len(seen)


def _discard(path):
    try:
        path.unlink(missing_ok=True)
        path.parent.rmdir()
    except OSError:
        logger.exception("upload_cleanup_failed", job_id=path.parent.name)


def _stage(path, content):
    path.parent.mkdir(parents=True, exist_ok=False)
    try:
        stream = path.open("xb")
    except OSError:
        # The directory was exclusively created above. Never unlink an existing file.
        try:
            path.parent.rmdir()
        except OSError:
            logger.exception("upload_directory_cleanup_failed", job_id=path.parent.name)
        raise
    try:
        with stream:
            stream.write(content)
    except OSError:
        _discard(path)
        raise


async def accept(db, content, filename, display_name, force_fresh, *, api_key_id=None):
    external = api_key_id is not None
    if len(display_name) > 500 or len(filename.encode("utf-8")) > 255:
        raise HTTPException(422, "Upload filename too long.")
    prepared = await asyncio.to_thread(prepare, content, filename, external=external)
    addresses, duplicates = prepared
    job_id = str(uuid4())
    key = f"local:{job_id}/{filename}"
    path = local_upload_path(job_id, filename)
    try:
        staging = asyncio.create_task(asyncio.to_thread(_stage, path, content))
        try:
            await asyncio.shield(staging)
        except asyncio.CancelledError:
            # The worker thread cannot be cancelled halfway through a file write.
            await staging
            await asyncio.to_thread(_discard, path)
            raise
    except OSError as exc:
        logger.exception("upload_storage_failed", job_id=job_id)
        detail = "Failed to save uploaded file."
        raise HTTPException(500, {"code": "storage_error", "message": detail} if external else detail) from exc

    try:
        exclusions = 0 if external else await controls.suppressed_count(db, addresses)
        actor = f"API key {api_key_id}" if external else "Workspace"
        await controls.charge(db, actor, "upload.accepted", len(addresses), job_id)
        db.add(Job(job_id=job_id, file_name=display_name, s3_key=key,
                   status=JobStatus.processing, current_stage="uploading", progress_percent=0,
                   total=len(addresses), duplicate_emails_removed=duplicates,
                   force_fresh=force_fresh, created_at=utc_now_naive()))
        await db.flush()
    except BaseException:
        try:
            await db.rollback()
        finally:
            await asyncio.to_thread(_discard, path)
        raise
    # On a lost COMMIT acknowledgement the job may exist. Keep its source.
    try:
        await db.commit()
    except BaseException:
        logger.exception("upload_commit_uncertain", job_id=job_id)
        raise
    return job_id, key, prepared, exclusions
