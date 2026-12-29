import asyncio
from validators.syntax_validator import canonical_email
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
import csv
from tempfile import SpooledTemporaryFile
from services.dashboard_cache import cached_read
from services.delivery_history import enrich_rows, provider_for
from services.controls import export_policy
from models.database import get_db
from models.models import Email, Job, EmailStatus, JobStatus
from schemas.schemas import PaginatedEmailsResponse, EmailVerifyResponse
from utils.status_buckets import email_bucket_case as bucket_case
from .dashboard_common import _counts, IST_OFFSET

router = APIRouter(tags=["Dashboard"])


FLAGGED_FILTER_OPTIONS = {"any", "disposable", "role_based", "catch_all"}

# Reason filter options (map to backend reason_code values)
REASON_FILTER_MAP = {
    "smtp_rejected": ["SMTP_REJECTED"],
    "catch_all": ["CATCH_ALL_MASKED"],
    "disposable": ["DISPOSABLE_DOMAIN"],
    "role_based": ["ROLE_BASED_ADDRESS"],
    "domain_not_found": ["DOMAIN_NOT_FOUND"],
    "invalid_syntax": ["SYNTAX_INVALID"],
    "mx_missing": ["NO_MX_RECORDS"],
    "temp_failure": ["DNS_UNAVAILABLE", "SMTP_TIMEOUT", "SMTP_BLOCKED", "SMTP_TEMP_FAILURE", "SMTP_RECIPIENT_LIMIT", "GREYLISTED_UNCONFIRMED", "DNS_TIMEOUT_ASSUMED", "SMTP_AMBIGUOUS_TRUSTED"],
    "rate_limited": ["SMTP_RATE_LIMITED"],
    # FIX: determine_sub_status() can return "smtp_mailbox_full" (reason_code
    # SMTP_MAILBOX_FULL) for SmtpOutcome.MAILBOX_FULL, but no filter group
    # ever included it — those emails had no matching "Reason" filter option.
    "mailbox_full": ["SMTP_MAILBOX_FULL"],
    "unknown": ["UNKNOWN_ERROR", "SMTP_INCONCLUSIVE"],
    "unconfirmed": ["MAILBOX_ACCEPTED_UNVERIFIED", "SMTP_GATEWAY_ACCEPTED", "SMTP_MAILBOX_DISABLED"],
    "provider_risk": ["MAILBOX_CONFIRMED_HIGH_RISK_PROVIDER"],
}


# ── FIX (audit #7): server-side sort for /emails ─────────────────────────────
# Whitelisted so sort_by can never be interpolated into raw SQL.
SORTABLE_EMAIL_FIELDS = {"email", "domain", "status", "score", "verified_at", "created_at", "reason_code"}
DEFAULT_EMAIL_SORT_BY = "created_at"
DEFAULT_EMAIL_SORT_ORDER = "desc"


def _display_reason():
    # Older inconclusive SMTP outcomes were saved as hard rejections.
    return case(
        (and_(Email.status == EmailStatus.invalid, Email.syntax_valid.is_(False)), "SYNTAX_INVALID"),
        (and_(Email.reason_code == "SMTP_REJECTED",
              Email.smtp_outcome == "evasion_suspected"), "MAILBOX_ACCEPTED_UNVERIFIED"),
        else_=Email.reason_code,
    )


def _email_row(row):
    item = EmailVerifyResponse.model_validate(row)
    if item.status == EmailStatus.invalid and item.syntax_valid is False:
        item.reason_code = "SYNTAX_INVALID"
    if item.reason_code == "SMTP_REJECTED" and (item.smtp_outcome or "").lower() == "evasion_suspected":
        item.reason_code = "MAILBOX_ACCEPTED_UNVERIFIED"
        item.sub_status = "mailbox_accepted_unverified"
        item.smtp_valid = None
    if item.result in {"unknown", "processing", "error"}:
        item.score = None
    if item.sub_status == "smtp_ambiguous_trusted":
        item.smtp_valid = None
    return item


def _upload_addresses(key, filename):
    from api.v1.endpoints.bulk import _original_sheet
    _, column, rows = _original_sheet(key, filename)
    return {canonical_email(row[column]) for row in rows
            if column < len(row) and "@" in row[column]}


@cached_read(60)
async def _upload_scope(job_id, db):
    """Keep original membership when re-verification moves the unique email row."""
    if not job_id:
        return None
    job = await db.scalar(select(Job).where(Job.job_id == job_id))
    if not job:
        raise HTTPException(404, "Upload not found")
    linked = Email.job_id == job_id
    if job.status != JobStatus.completed or not job.s3_key:
        return linked
    # Most files still have all their addresses. Prefer the indexed job_id
    # lookup and only open the sheet when some links have moved.
    if job.total and await db.scalar(select(func.count(Email.id)).where(linked)) == job.total:
        return linked
    # This helper runs only in read-only report handlers. Detach the loaded
    # metadata and release the connection before slow XLSX or object storage
    # reads. The reusable session checks out a live connection on its next query.
    await db.close()
    try:
        addresses = await asyncio.to_thread(_upload_addresses, job.s3_key, job.file_name)
    except FileNotFoundError:
        return linked
    except Exception as exc:
        raise HTTPException(422, "Could not read the original upload") from exc
    match = Email.email.in_(addresses)
    if job.created_at:
        match = and_(match, Email.verified_at >= job.created_at)
    return or_(linked, match)


def _email_query(search, status, domain, domain_exact, score_min, score_max, date_from, date_to, flagged, reason, scope=None, preset=None):
    query = select(Email)
    if scope is not None:
        query = query.where(scope)

    if search:
        query = query.where(Email.email.contains(canonical_email(search), autoescape=True))

    BUCKET_NAMES = {"safe", "risky", "unsafe", "unknown", "processing", "error"}
    if status:
        if status in {"processing", "error"}:
            query = query.where(Email.status == EmailStatus(status))
        elif status in BUCKET_NAMES:
            query = query.where(Email.verdict == status)
        else:
            try:
                query = query.where(Email.status == EmailStatus(status))
            except ValueError:
                raise HTTPException(422, "Unknown status")

    if domain:
        if domain_exact:
            query = query.where(Email.domain == domain.strip().lower())
        else:
            query = query.where(Email.domain.contains(domain.strip().lower(), autoescape=True))

    if score_min is not None or score_max is not None:
        # Processing and failed rechecks can retain the previous check's score.
        query = query.where(Email.verdict.in_(("safe", "risky", "unsafe")))
    if score_min is not None:
        query = query.where(Email.score >= score_min)
    if score_max is not None:
        query = query.where(Email.score <= score_max)

    if score_min is not None and score_max is not None and score_min > score_max:
        raise HTTPException(422, "Minimum score exceeds maximum")
    try:
        start = datetime.strptime(date_from, "%Y-%m-%d") - IST_OFFSET if date_from else None
        end = datetime.strptime(date_to, "%Y-%m-%d") - IST_OFFSET + timedelta(days=1) if date_to else None
    except ValueError:
        raise HTTPException(422, "Use YYYY-MM-DD for verification dates")
    if start and end and start >= end:
        raise HTTPException(422, "Start date must not follow end date")
    if start:
        query = query.where(Email.verified_at >= start)
    if end:
        query = query.where(Email.verified_at < end)

    if flagged and flagged not in FLAGGED_FILTER_OPTIONS:
        raise HTTPException(422, "Unknown address flag")
    if reason and reason not in REASON_FILTER_MAP:
        raise HTTPException(422, "Unknown reason")
    if flagged == "any":
        query = query.where(
            or_(Email.disposable.is_(True), Email.role_based.is_(True), Email.catch_all.is_(True))
        )
    elif flagged in FLAGGED_FILTER_OPTIONS:
        query = query.where(getattr(Email, flagged).is_(True))

    # Reason filter (maps to reason_code)
    if reason and reason in REASON_FILTER_MAP:
        reason_codes = REASON_FILTER_MAP[reason]
        query = query.where(_display_reason().in_(reason_codes))

    return export_policy(query, status, preset) if preset else query


@cached_read(15)
async def _filtered_counts(db, criteria):
    bucket = Email.verdict
    query = _email_query(*criteria)
    if criteria[1] in {"safe", "unsafe", "risky", "unknown", "processing", "error"}:
        count = (await db.execute(query.with_only_columns(func.count(Email.id)))).scalar_one()
        return {criteria[1]: count}
    stmt = query.with_only_columns(bucket, func.count(Email.id)).group_by(bucket)
    return dict((await db.execute(stmt)).all())


def _email_order(sort_by, direction):
    field = sort_by if sort_by in SORTABLE_EMAIL_FIELDS else "created_at"
    column = getattr(Email, field)
    # Match the bucket displayed by the table, including role and catch-all overrides.
    if field == "status":
        fields = (Email.verdict, Email.created_at, Email.id)
        return tuple(col.asc() if direction == "asc" else col.desc() for col in fields)
    if field == "reason_code":
        column = _display_reason()
    if field == "score":
        column = case((Email.verdict.in_(["unknown", "error", "processing"]), None), else_=Email.score)
    order = (column.asc(), Email.id.asc()) if direction == "asc" else (column.desc(), Email.id.desc())
    # MySQL and SQLite already put NULL last on descending reads.
    # A leading IS NULL expression prevents an index-ordered LIMIT.
    if field == "verified_at" and direction == "desc":
        return order
    if field in {"score", "verified_at", "domain", "reason_code"}:
        return (column.is_(None).asc(), *order)
    return order



def _summarize_emails(rows):
    counts = dict.fromkeys(("safe", "risky", "unsafe", "unknown", "processing", "error"), 0)
    reasons = {key: {} for key in counts}
    names = {code: key for key, codes in REASON_FILTER_MAP.items() for code in codes}
    for status, code, count in rows:
        counts[status] += count
        name = names.get(code)
        if name and status not in ("processing", "error"):
            group = reasons[status]
            group[name] = group.get(name, 0) + count
    return {"counts": counts, "reasons": reasons}


@router.get("/emails/insights")
@cached_read(30)
async def email_insights(
    search: str | None = None, domain: str | None = None, domain_exact: bool = False,
    score_min: int | None = Query(None, ge=0, le=100),
    score_max: int | None = Query(None, ge=0, le=100),
    date_from: str | None = None, date_to: str | None = None,
    flagged: str | None = None, reason: str | None = None,
    db: AsyncSession = Depends(get_db),
    job_id: str | None = None,
    preset: str | None = None,
):
    """Status tabs share one breakdown across all matching pages."""
    query = _email_query(search, None, domain, domain_exact, score_min, score_max,
                         date_from, date_to, flagged, reason, await _upload_scope(job_id=job_id, db=db), preset)
    fields = (Email.verdict, _display_reason())
    stmt = query.with_only_columns(*fields, func.count(Email.id)).group_by(*fields)
    return _summarize_emails((await db.execute(stmt)).all())


@router.get("/emails/rows", response_model=list[EmailVerifyResponse], response_model_exclude_defaults=True)
@cached_read(15)
async def email_rows(
    page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100),
    search: str | None = None, status: str | None = None,
    domain: str | None = None, domain_exact: bool = False,
    score_min: int | None = Query(None, ge=0, le=100),
    score_max: int | None = Query(None, ge=0, le=100),
    date_from: str | None = None, date_to: str | None = None,
    flagged: str | None = None, reason: str | None = None,
    sort_by: str = "created_at", sort_order: str = "desc",
    db: AsyncSession = Depends(get_db),
    job_id: str | None = None,
    preset: str | None = None,
):
    """Return just the visible rows without waiting for counts."""
    query = _email_query(search, status, domain, domain_exact, score_min, score_max,
                         date_from, date_to, flagged, reason, await _upload_scope(job_id=job_id, db=db), preset)
    stmt = query.order_by(*_email_order(sort_by, sort_order)).offset((page-1)*size).limit(size)
    rows = (await db.scalars(stmt)).all()
    return await enrich_rows(db, rows, [_email_row(row) for row in rows])


@router.get("/emails", response_model=PaginatedEmailsResponse)
async def list_emails(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    search: str | None = Query(default=None),
    status: str | None = Query(default=None),
    domain: str | None = Query(default=None),
    domain_exact: bool = Query(default=False, description="If true, match Email.domain exactly instead of substring — used when navigating from a known domain (Domains page, Dashboard) rather than free-text typing"),
    score_min: int | None = Query(default=None, ge=0, le=100),
    score_max: int | None = Query(default=None, ge=0, le=100),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    flagged: str | None = Query(default=None),
    reason: str | None = Query(default=None, description=f"One of {sorted(REASON_FILTER_MAP.keys())}"),
    include_counts: bool = Query(True),
    order: str = Query(default="asc"),
    # FIX (audit #7): real server-side sort. `order` (asc|desc on created_at)
    # is kept for backward compat with existing callers (e.g.
    # VerifyEmailPage's "Recent Verifications"); sort_by/sort_order is the
    # new, general per-column contract mirroring /domains.
    sort_by: str | None = Query(
        default=None,
        description=f"One of {sorted(SORTABLE_EMAIL_FIELDS)}. Omit to fall back to created_at.",
    ),
    sort_order: str = Query(default=DEFAULT_EMAIL_SORT_ORDER, description="asc | desc"),
    db: AsyncSession = Depends(get_db),
    job_id: str | None = None,
    preset: str | None = None,
):
    criteria = (search, status, domain, domain_exact, score_min, score_max, date_from, date_to, flagged, reason, await _upload_scope(job_id=job_id, db=db), preset)
    query = _email_query(*criteria)
    if include_counts and not job_id and not preset and not any(criteria[:-2]) and score_min is None and score_max is None:
        total, _, counts, _, _, _ = await _counts(db=db)
    elif include_counts:
        counts = await _filtered_counts(db=db, criteria=criteria)
        total = sum(counts.values())
    else:
        counts = {}
        total = (await db.execute(query.with_only_columns(func.count(Email.id)))).scalar_one()
    offset = (page - 1) * size
    order_col = _email_order(sort_by, sort_order if sort_by else order)
    items_result = await db.execute(
        query.order_by(*order_col).offset(offset).limit(size)
    )
    rows = items_result.scalars().all()
    items = await enrich_rows(db, rows, [_email_row(row) for row in rows])

    return PaginatedEmailsResponse(
        items=items,
        bucket_counts=counts,
        total=total,
        page=page,
        size=size,
        pages=(total + size - 1) // size,
    )


async def _csv_export(db, statement, fields, serialize, filename, scalar):
    # FastAPI 0.111 closes request dependencies before streaming the body.
    # Finish the cursor first and spill large exports to disk, keeping RAM bounded.
    output = SpooledTemporaryFile(max_size=1024 * 1024, mode="w+", encoding="utf-8", newline="")
    try:
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        result = await db.stream(statement.execution_options(yield_per=500))
        try:
            async for batch in (result.scalars() if scalar else result).partitions(500):
                writer.writerows(serialize(item) for item in batch)
        finally:
            await result.close()
        small = output.tell() <= 256 * 1024
        output.seek(0)
    except BaseException:
        output.close()
        raise

    headers = {"Content-Disposition": f"attachment; filename={filename}"}
    if small:
        with output:
            return Response(output.read(), media_type="text/csv", headers=headers)

    def chunks():
        with output:
            while part := output.read(65536):
                yield part

    return StreamingResponse(chunks(), media_type="text/csv", headers=headers)


@router.get("/emails/export")
async def export_emails(
    preset: str | None = None,
    search: str | None = Query(default=None),
    status: str | None = Query(default=None),
    domain: str | None = Query(default=None),
    domain_exact: bool = Query(default=False),
    score_min: int | None = Query(default=None, ge=0, le=100),
    score_max: int | None = Query(default=None, ge=0, le=100),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    flagged: str | None = Query(default=None),
    reason: str | None = Query(default=None),
    sort_by: str | None = Query(default=None),
    sort_order: str = Query(default=DEFAULT_EMAIL_SORT_ORDER),
    db: AsyncSession = Depends(get_db),
    job_id: str | None = None,
):
    query = _email_query(search, status, domain, domain_exact, score_min, score_max, date_from, date_to, flagged, reason, await _upload_scope(job_id=job_id, db=db))
    order_col = _email_order(sort_by, sort_order)

    query = export_policy(query, status, preset)
    # Flat rows avoid building ORM entities (and loading unrelated columns)
    # for a one-pass CSV export. Keep ORM columns for workspace filtering.
    query = query.with_only_columns(
        Email.email, Email.domain, Email.status, Email.score, Email.smtp_diagnostics,
        Email.syntax_valid, Email.domain_exists, Email.mx_found, Email.smtp_valid,
        Email.disposable, Email.role_based, Email.catch_all, Email.verified_at,
        Email.spf_valid, Email.dmarc_valid, Email.smtp_outcome, Email.smtp_response_code,
        Email.sub_status, Email.confidence, Email.reason_code,
        bucket_case().label("bucket"), _display_reason().label("effective"))

    def serialize(e):
        bucket, effective = e.bucket, e.effective
        corrected = effective == "MAILBOX_ACCEPTED_UNVERIFIED" and effective != e.reason_code
        return {
            "email": e.email,
            "result": bucket,
            "stored_reason_code": e.reason_code,
            "domain": e.domain,
            "status": e.status.value if e.status else "",
            "score": e.score if bucket in {"safe", "risky", "unsafe"} else None,
            "provider": provider_for(e.smtp_diagnostics, None)[0] or
                        ("Other" if (e.smtp_diagnostics or {}).get("provider") else "Unknown"),
            "syntax_valid": e.syntax_valid,
            "domain_exists": e.domain_exists,
            "mx_found": e.mx_found,
            "smtp_valid": None if corrected or e.sub_status == "smtp_ambiguous_trusted" else e.smtp_valid,
            "disposable": e.disposable,
            "role_based": e.role_based,
            "catch_all": e.catch_all,
            "verified_at": str(e.verified_at) if e.verified_at else "",
            # New columns per specification:
            "spf_valid": "Yes" if e.spf_valid is True else ("No" if e.spf_valid is False else ""),
            "dmarc_valid": "Yes" if e.dmarc_valid is True else ("No" if e.dmarc_valid is False else ""),
            "smtp_outcome": e.smtp_outcome if e.smtp_outcome is not None else "",
            "smtp_response_code": str(e.smtp_response_code) if e.smtp_response_code is not None else "",
            "sub_status": effective.lower() if corrected else (e.sub_status or ""),
            "confidence": e.confidence if e.confidence is not None else "",
            "reason_code": effective or "",
        }

    return await _csv_export(db, query.order_by(*order_col),
        ["email","domain","status","score","provider","syntax_valid","domain_exists","mx_found","smtp_valid","disposable","role_based","catch_all","verified_at","spf_valid","dmarc_valid","smtp_outcome","smtp_response_code","sub_status","confidence","reason_code","result","stored_reason_code"],
        serialize, "export.csv", scalar=False)


# ── Domains ───────────────────────────────────────────────────────────────
