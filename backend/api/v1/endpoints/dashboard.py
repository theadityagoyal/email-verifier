import asyncio
from validators.syntax_validator import canonical_email
from services import domain_report as report, bulk_dns
from services.deletion import prune_domains
from services.domain_age import domain_age
from models.models import SmtpRetryQueue
from datetime import datetime, timedelta

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import and_, case, cast, delete, func, Integer, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
import csv
from tempfile import SpooledTemporaryFile
from services.dashboard_cache import cached_read, drop_workspace_reads
from services.delivery_history import enrich_rows, provider_for
from services.controls import export_policy, log_event
from models.tenant import current_org
from models.database import get_db
from models.models import Email, Domain, Job, EmailStatus, JobStatus
from schemas.schemas import (
    DashboardStats, PaginatedEmailsResponse, DomainStats,
    EmailVerifyResponse,
    DomainOverview, PaginatedDomainsResponse,
    FlaggedOverview, DomainSummary,
)
from utils.logging import get_logger
from utils.status_buckets import email_bucket_case as bucket_case
from utils.timezone import utc_now_naive

router = APIRouter(tags=["Dashboard"])
logger = get_logger(__name__)

ALL_STATUSES = list(EmailStatus)

LOW_SAMPLE_THRESHOLD = 5
RISK_HEALTHY_MAX = 10
RISK_WATCH_MAX = 30
NEW_DOMAIN_DAYS = 7
TREND_WINDOW_DAYS = 7
TREND_DELTA_PCT = 2

DAY_TREND_HOURS = 24
SPEED_WINDOW_MINUTES = 5
PROCESSING_TIME_WINDOW_HOURS = 24

MAX_REASONABLE_PROCESSING_SECONDS = 300

LEGACY_SORT_MAP = {
    "risk": ("risk_percent", "desc"),
    "total": ("total_emails", "desc"),
    "trust": ("risk_percent", "asc"),
    "domain": ("domain", "asc"),
    "newest": ("first_seen", "desc"),
}

SORTABLE_DOMAIN_FIELDS = {
    "domain", "total_emails", "safe", "risky", "unsafe",
    "risk_percent", "trend", "mx_status", "first_seen",
}
DEFAULT_SORT_BY = "first_seen"
DEFAULT_SORT_ORDER = "desc"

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

# ── FIX (audit #2): domain verdict labels, kept in sync with _verdict() ─────
DOMAIN_VERDICT_OPTIONS = {"Healthy", "Watch", "High Risk", "Low Sample"}
DOMAIN_MX_STATUS_OPTIONS = {"Valid", "No MX", "Unknown"}
DOMAIN_FLAG_OPTIONS = {"Disposable", "Role Based", "Catch All"}


async def _compute_dashboard_trends(db: AsyncSession):
    now = utc_now_naive()
    day_start = now - timedelta(hours=DAY_TREND_HOURS)
    prev_start = now - timedelta(hours=DAY_TREND_HOURS * 2)

    window_expr = case((Email.created_at >= day_start, "recent"), else_="previous")
    bucket_expr = bucket_case()

    rows = (await db.execute(
        select(Email.status, bucket_expr, window_expr, func.count(Email.id))
        .where(Email.created_at >= prev_start)
        .group_by(Email.status, bucket_expr, window_expr)
    )).all()
    status_window_map, bucket_window_map = {}, {}
    for status, bucket, window, count in rows:
        for mapping, key in ((status_window_map, status), (bucket_window_map, bucket)):
            counts = mapping.setdefault(key, {})
            counts[window] = counts.get(window, 0) + count

    per_status_trend = {}
    for s in ALL_STATUSES:
        windows = status_window_map.get(s, {})
        recent = windows.get("recent", 0)
        prev = windows.get("previous", 0)
        per_status_trend[s.value] = recent - prev

    bucket_trend_pct = {}
    total_recent = 0
    total_prev = 0
    for b in ["safe", "risky", "unsafe", "unknown", "processing", "error"]:
        windows = bucket_window_map.get(b, {})
        recent = windows.get("recent", 0)
        prev = windows.get("previous", 0)
        total_recent += recent
        total_prev += prev
        if prev > 0:
            bucket_trend_pct[b] = round(((recent - prev) / prev) * 100, 1)
        else:
            bucket_trend_pct[b] = 100.0 if recent > 0 else 0.0

    if total_prev > 0:
        total_trend_pct = round(((total_recent - total_prev) / total_prev) * 100, 1)
    else:
        total_trend_pct = 100.0 if total_recent > 0 else 0.0

    return per_status_trend, bucket_trend_pct, total_trend_pct


async def _compute_speed_and_processing_time(db: AsyncSession):
    now = utc_now_naive()

    speed_start = now - timedelta(minutes=SPEED_WINDOW_MINUTES)
    proc_start = now - timedelta(hours=PROCESSING_TIME_WINDOW_HOURS)
    diff = func.timestampdiff(text("SECOND"), Email.created_at, Email.verified_at)
    valid = diff.between(0, MAX_REASONABLE_PROCESSING_SECONDS)
    recent = and_(valid, Email.verified_at >= proc_start, Email.status.in_(ALL_STATUSES))
    count, average, fallback, latest = (await db.execute(select(
        func.count(case((Email.verified_at >= speed_start, 1))),
        func.avg(case((recent, diff))),
        func.avg(case((and_(valid, Email.verified_at >= now - timedelta(hours=48)), diff))),
        select(func.max(Email.verified_at)).correlate(None).scalar_subquery(),
    ).where(Email.verified_at >= now - timedelta(hours=48)))).one()
    return (round(count / (SPEED_WINDOW_MINUTES * 60), 1),
            round(float(average if average is not None else (fallback or 0)) * 1000, 1), latest)


async def _compute_flagged_overview(db: AsyncSession, total_emails, total_flagged, high_priority):
    now = utc_now_naive()
    day_start = now - timedelta(hours=24)
    prev_start = now - timedelta(hours=48)
    week_start = now - timedelta(days=7)
    prev_week_start = now - timedelta(days=14)

    flagged_expr = or_(Email.disposable.is_(True), Email.role_based.is_(True), Email.catch_all.is_(True))

    def count_if(expr):
        return func.count(case((expr, 1)))

    today = Email.created_at >= day_start
    previous = and_(Email.created_at >= prev_start, Email.created_at < day_start)
    disposable = Email.disposable.is_(True)
    (last_7_days, prev_week_flagged,
     rt, pt, rf, pf, rd, pd_count) = (await db.execute(select(
        count_if(and_(flagged_expr, Email.created_at >= week_start)),
        count_if(and_(flagged_expr, Email.created_at >= prev_week_start, Email.created_at < week_start)),
        count_if(today), count_if(previous), count_if(and_(today, flagged_expr)),
        count_if(and_(previous, flagged_expr)), count_if(and_(today, disposable)),
        count_if(and_(previous, disposable)),
    ).where(Email.created_at >= prev_week_start))).one()
    flag_rate = round(total_flagged * 100 / total_emails, 1) if total_emails else 0.0

    def pct_delta(recent_val, prev_val):
        if prev_val:
            return round(((recent_val - prev_val) / prev_val) * 100, 1)
        return 100.0 if recent_val else 0.0

    total_flagged_trend_pct = pct_delta(rf, pf)
    high_priority_trend_pct = pct_delta(rd, pd_count)
    flag_rate_trend_pct = round((100 * rf / rt if rt else 0) - (100 * pf / pt if pt else 0), 1)
    last_7_days_trend_pct = pct_delta(last_7_days, prev_week_flagged)

    return FlaggedOverview(
        total_flagged=total_flagged,
        total_flagged_trend_pct=total_flagged_trend_pct,
        high_priority=high_priority,
        high_priority_trend_pct=high_priority_trend_pct,
        flag_rate=flag_rate,
        flag_rate_trend_pct=flag_rate_trend_pct,
        last_7_days=last_7_days,
        last_7_days_trend_pct=last_7_days_trend_pct,
    )


def _compute_domain_summary(domain_map):
    sample_domains = [d for d in domain_map.values() if not d["low_sample"]]
    total_domains_count = len(domain_map)
    avg_reputation = (
        round(sum(100 - d["risk_percent"] for d in sample_domains) / len(sample_domains))
        if sample_domains else 0
    )
    high_risk_count = sum(d["verdict"] == "High Risk" for d in sample_domains)

    def pct_delta(cur, prev):
        if prev:
            return round(((cur - prev) / prev) * 100, 1)
        return 100.0 if cur else 0.0

    def improving(row, window):
        bad, total = row["_windows"][window]
        old_bad, old_total = row["_windows"][window + 1]
        return bool(total and old_total and
                    (old_bad * total - bad * old_total) * 100 > TREND_DELTA_PCT * total * old_total)

    improving_count = sum(improving(d, 0) for d in sample_domains)
    prior_improving_count = sum(improving(d, 1) for d in sample_domains)
    prev_total_domains = sum(row["_previous_seen"] for row in domain_map.values())
    prev_sample = []
    for row in domain_map.values():
        bad, total = row["_windows"][1]
        if total >= LOW_SAMPLE_THRESHOLD:
            prev_sample.append(bad * 100 / total)

    prev_avg_reputation = round(sum(100 - r for r in prev_sample) / len(prev_sample)) if prev_sample else 0
    prev_high_risk_count = sum(1 for r in prev_sample if r >= RISK_WATCH_MAX)

    return DomainSummary(
        avg_reputation=avg_reputation,
        avg_reputation_trend_pct=pct_delta(avg_reputation, prev_avg_reputation),
        high_risk_count=high_risk_count,
        high_risk_trend_pct=pct_delta(high_risk_count, prev_high_risk_count),
        total_domains=total_domains_count,
        total_domains_trend_pct=pct_delta(total_domains_count, prev_total_domains),
        improving_count=improving_count,
        improving_trend_pct=pct_delta(improving_count, prior_improving_count),
    )


@cached_read(60)
async def _counts(db):
    # Collapse repeated status/flag combinations before evaluating the verdict.
    fields = (Email.status, Email.disposable, Email.role_based, Email.catch_all)
    grouped = select(*fields, func.count().label("n")).where(Email.organization_id == current_org.get()).group_by(*fields).subquery().c
    rows = (await db.execute(select(
        grouped.status, bucket_case(grouped), grouped.n,
        case((grouped.disposable.is_(True), grouped.n), else_=0),
        case((grouped.role_based.is_(True), grouped.n), else_=0),
        case((grouped.catch_all.is_(True), grouped.n), else_=0),
    ))).all()
    statuses = {item.value: 0 for item in ALL_STATUSES}
    buckets = dict.fromkeys(("safe", "risky", "unsafe", "unknown", "processing", "error"), 0)
    flags = dict.fromkeys(("disposable", "role_based", "catch_all"), 0)
    total = flagged = 0
    for status, name, count, *sums in rows:
        if any(sums):
            flagged += count
        total += count
        if status in statuses:
            statuses[status.value] += count
        buckets[name] += count
        for key, value in zip(flags, sums):
            flags[key] += int(value or 0)
    checked = buckets["safe"] + buckets["risky"] + buckets["unsafe"]
    trust = round(100 * buckets["safe"] / checked) if checked else 0
    return total, statuses, buckets, trust, flags, flagged


@router.get("/dashboard/summary")
@cached_read()
async def verification_summary(db: AsyncSession = Depends(get_db)):
    total, _, _, trust, _, _ = await _counts(db=db)
    _, average, _ = await _compute_speed_and_processing_time(db)
    return {"total_emails": total, "trust_score": trust, "avg_processing_time_ms": average}


IST_OFFSET = timedelta(hours=5, minutes=30)


def _day_start(days, now):
    return (now + IST_OFFSET).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)


@router.get("/dashboard/activity")
@cached_read()
async def _activity(days: int = Query(7, ge=1, le=365), db: AsyncSession = Depends(get_db)):
    """Current classifications grouped by the date each address was added."""
    start = _day_start(days, utc_now_naive())
    day = func.date(func.timestampadd(text("MINUTE"), 330, Email.created_at))
    bucket = bucket_case()
    rows = (await db.execute(
        select(day, bucket, func.count(Email.id))
        .where(Email.created_at >= start - IST_OFFSET,
               Email.created_at < start + timedelta(days=days) - IST_OFFSET)
        .group_by(day, bucket)
    )).all()
    daily = {}
    for offset in range(days):
        date = (start + timedelta(days=offset)).date().isoformat()
        daily[date] = dict(date=date, safe=0, risky=0, unsafe=0, unknown=0, processing=0, error=0)
    for date, name, count in rows:
        daily[str(date)][name] = count
    return list(daily.values())


@router.get("/dashboard/overview")
@cached_read()
async def dashboard_overview(db: AsyncSession = Depends(get_db)):
    total, _, buckets, _, flags, flagged = await _counts(db=db)
    job = (await db.execute(
        select(Job.job_id, Job.file_name, Job.processed, Job.total)
        .where(Job.status == JobStatus.processing)
        .order_by(Job.started_at.desc(), Job.job_id).limit(1)
    )).mappings().first()
    return {"total": total, "buckets": buckets, "flags": flags, "flagged": flagged,
            "active_job": dict(job) if job else None}


@router.get("/dashboard/stats", response_model=DashboardStats)
@cached_read()
async def get_dashboard_stats(days: int = Query(7, ge=1, le=365), db: AsyncSession = Depends(get_db)):
    domain_map = await report.snapshot(_report_rows)
    total_emails, per_status_counts, bucket_counts, trust_score, flagged_counts, flagged = await _counts(db=db)
    daily_volume = await _activity(db=db, days=days)

    active_job_row = (
        await db.execute(
            select(Job).where(Job.status == JobStatus.processing).order_by(Job.started_at.desc()).limit(1)
        )
    ).scalar_one_or_none()

    active_job = None
    if active_job_row:
        active_job = {
            "job_id": active_job_row.job_id,
            "file_name": active_job_row.file_name,
            "progress_percent": active_job_row.progress_percent,
            "processed": active_job_row.processed,
            "total": active_job_row.total,
        }

    per_status_trend, bucket_trend_pct, total_emails_trend_pct = await _compute_dashboard_trends(db)
    verification_speed, avg_processing_time_ms, last_sync_at = await _compute_speed_and_processing_time(db)
    flagged_overview = await _compute_flagged_overview(db, total_emails, flagged, flagged_counts["disposable"])
    domain_summary = await asyncio.to_thread(_compute_domain_summary, domain_map)

    return DashboardStats(
        total_emails=total_emails,
        per_status_counts=per_status_counts,
        bucket_counts=bucket_counts,
        trust_score=trust_score,
        flagged_counts=flagged_counts,
        daily_volume=daily_volume,
        active_job=active_job,
        per_status_trend=per_status_trend,
        bucket_trend_pct=bucket_trend_pct,
        total_emails_trend_pct=total_emails_trend_pct,
        verification_speed=verification_speed,
        avg_processing_time_ms=avg_processing_time_ms,
        flagged_overview=flagged_overview,
        domain_summary=domain_summary,
        generated_at=utc_now_naive(),
        last_sync_at=last_sync_at,
    )

@router.get("/dashboard/domains/new-per-day")
@cached_read()
async def get_new_domains_per_day(
    days: int = Query(default=7, ge=1, le=90),
    db: AsyncSession = Depends(get_db),
):
    """Return count of domains first seen per day for the last N days."""
    data = await report.snapshot(_report_rows)
    start_date = _day_start(days, utc_now_naive()) - IST_OFFSET
    counts = {}
    for row in data.values():
        first = row["first_seen"]
        if first is not None and first >= start_date:
            key = (first + IST_OFFSET).date().isoformat()
            counts[key] = counts.get(key, 0) + 1
    dates = [(start_date + IST_OFFSET + timedelta(days=i)).date().isoformat() for i in range(days)]
    return [{"date": day, "count": counts.get(day, 0)} for day in dates]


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


def _email_query(search, status, domain, domain_exact, score_min, score_max, date_from, date_to, flagged, reason, scope=None):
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

    return query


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
):
    """Status tabs share one breakdown across all matching pages."""
    query = _email_query(search, None, domain, domain_exact, score_min, score_max,
                         date_from, date_to, flagged, reason, await _upload_scope(job_id=job_id, db=db))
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
):
    """Return just the visible rows without waiting for counts."""
    query = _email_query(search, status, domain, domain_exact, score_min, score_max,
                         date_from, date_to, flagged, reason, await _upload_scope(job_id=job_id, db=db))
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
):
    criteria = (search, status, domain, domain_exact, score_min, score_max, date_from, date_to, flagged, reason, await _upload_scope(job_id=job_id, db=db))
    query = _email_query(*criteria)
    if include_counts and not job_id and not any(criteria[:-1]) and score_min is None and score_max is None:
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

def _domain_aggregate_subquery(trend_at: datetime | None = None, *, domains=None, extra=(), scope=None):
    # The generated verdict is indexed with the domain and date fields.
    bucket_expr = Email.verdict

    stmt = (
        select(
            Email.domain.label("domain"),
            func.count(Email.id).label("total_emails"),
            func.sum(case((bucket_expr == "safe", 1), else_=0)).label("safe_count"),
            func.sum(case((bucket_expr == "risky", 1), else_=0)).label("risky_count"),
            func.sum(case((bucket_expr == "unknown", 1), else_=0)).label("unknown_count"),
            func.sum(case((bucket_expr == "unsafe", 1), else_=0)).label("unsafe_count"),
            func.sum(case((bucket_expr == "processing", 1), else_=0)).label("processing_count"),
            func.sum(case((bucket_expr == "error", 1), else_=0)).label("error_count"),
            func.sum(cast(Email.disposable, Integer)).label("disposable_count"),
            func.sum(cast(Email.role_based, Integer)).label("role_based_count"),
            func.sum(cast(Email.catch_all, Integer)).label("catch_all_count"),
            func.min(Email.created_at).label("first_seen"),
        )
        .where(Email.domain.isnot(None))
        .group_by(Email.domain)
    )

    if scope is not None:
        stmt = stmt.where(scope)
    if domains is not None:
        stmt = stmt.where(Email.domain.in_(domains))
    if extra:
        stmt = stmt.add_columns(*extra)
    if trend_at is not None:
        # Share three weekly windows between the dashboard and domain trends.
        window = trend_at - timedelta(days=TREND_WINDOW_DAYS)
        previous = window - timedelta(days=TREND_WINDOW_DAYS)
        prior = previous - timedelta(days=TREND_WINDOW_DAYS)
        prev_window = and_(Email.created_at >= previous, Email.created_at < window)
        stmt = stmt.add_columns(func.count(case((prev_window, 1))).label("previous_seen"))
        classified = bucket_expr.in_(["safe", "risky", "unsafe"])
        bad = bucket_expr.in_(["risky", "unsafe"])
        for label, condition in (
            ("recent", Email.created_at >= window),
            ("prev", prev_window),
            ("prior", and_(Email.created_at >= prior, Email.created_at < previous)),
        ):
            stmt = stmt.add_columns(
                func.count(case((and_(condition, classified), 1))).label(label + "_total"),
                func.count(case((and_(condition, bad), 1))).label(label + "_bad"),
            )

    return stmt.where(Email.organization_id == current_org.get()).subquery()


def _verdict(total_emails: int, risk_percent: float) -> str:
    if total_emails < LOW_SAMPLE_THRESHOLD:
        return "Low Sample"
    if risk_percent < RISK_HEALTHY_MAX:
        return "Healthy"
    if risk_percent < RISK_WATCH_MAX:
        return "Watch"
    return "High Risk"


async def _report_rows(domains, scope=None, session=None):
    from models.database import ApiSession
    from sqlalchemy.exc import DBAPIError
    now = utc_now_naive()
    valid = Email.verdict.notin_(["processing", "error"])
    def count_dates(condition):
        return func.count(case((and_(valid, condition), 1)))

    grouped = _domain_aggregate_subquery(domains=domains, scope=scope, trend_at=now if scope is None else None, extra=[
        func.max(case((valid, Email.verified_at))).label("last_verified"),
        count_dates(Email.verified_at >= now - timedelta(days=7)).label("recent"),
        count_dates(Email.verified_at >= now - timedelta(days=30)).label("month_count"),
        count_dates(Email.verified_at < now - timedelta(days=90)).label("stale"),
    ])
    mx = case((or_(Domain.mx_records.is_(None), func.json_type(Domain.mx_records) == "NULL"), "Unknown"),
              (func.json_length(Domain.mx_records) == 0, "No MX"), else_="Valid")
    stmt = select(grouped, mx.label("mx_status"), Domain.mx_records).outerjoin(
        Domain, and_(grouped.c.domain == Domain.domain, Domain.organization_id == current_org.get()))
    if session is not None:
        records = (await session.execute(stmt)).mappings().all()
    else:
        for attempt in range(2):
            try:
                async with ApiSession() as db:
                    records = (await db.execute(stmt)).mappings().all()
                break
            except DBAPIError as exc:
                if attempt or not exc.connection_invalidated:
                    raise
                await asyncio.sleep(0.2)
    return await asyncio.to_thread(lambda: {
        r.domain.lower(): report.summarize(r, _verdict) for r in records
    })


@cached_read(30)
async def _upload_domain_rows(job_id, db):
    scope = await _upload_scope(job_id=job_id, db=db)
    return await _report_rows(None, scope, db)


@router.get("/domains/report")
async def domain_report(
    page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100),
    search: str = "", risk_filter: str = "", mx_status: str = "", flags: str = "",
    min_emails: int = Query(0, ge=0), volume: str = "", provider: str = "",
    quality: str = "", age: str = "", sort_by: str = "priority", sort_order: str = "desc",
    download: bool = False, job_id: str | None = None, db: AsyncSession = Depends(get_db),
):
    for value, choices in (
        (risk_filter, DOMAIN_VERDICT_OPTIONS), (mx_status, DOMAIN_MX_STATUS_OPTIONS),
        (flags, DOMAIN_FLAG_OPTIONS), (volume, {"1-10", "11-50", "51-100", "101+"}),
        (provider, {"Public","Custom","Disposable"}), (quality, {"Unsafe","Risky","Safe"}),
        (age, {"recent","month_count","stale"}),
    ):
        if value and value not in choices:
            raise HTTPException(422, "Invalid domain filter")
    if sort_by not in (SORTABLE_DOMAIN_FIELDS - {"trend"}) | {"priority","unsafe_rate","risky_rate","last_verified"} or sort_order not in ("asc","desc"):
        raise HTTPException(422, "Invalid domain sort")
    if job_id:
        data = await _upload_domain_rows(job_id=job_id, db=db)
    else:
        data = await report.snapshot(_report_rows)
    rows, overview = await asyncio.to_thread(report.report_view, data, search, risk_filter, mx_status, flags,
                                   min_emails, volume, provider, quality, age, sort_by, sort_order)
    if download:
        return StreamingResponse(report.csv_rows(rows), media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=domains.csv"})
    items = [{k: v for k, v in row.items() if k not in {"mx_records", "trend", "_windows", "_previous_seen"}}
             for row in rows[(page-1)*size:page*size]]
    return {"items": items, "total": len(rows),
            "pages": (len(rows)+size-1)//size, "overview": overview}


@router.get("/domains/age")
def get_domain_age(domain: str = Query(min_length=1, max_length=255)):
    return domain_age(domain)


@router.get("/domains/details")
@cached_read()
async def domain_details(domain: str = Query(min_length=1, max_length=255), db: AsyncSession = Depends(get_db), job_id: str | None = None):
    now = utc_now_naive()
    bucket = bucket_case()
    where = Email.domain == domain
    if job_id:
        where = and_(where, await _upload_scope(job_id=job_id, db=db))
    mx = await db.scalar(select(Domain.mx_records).where(Domain.domain == domain))
    dns = (await db.execute(select(Email.spf_valid, Email.dmarc_valid, Email.dns_checked_at)
           .where(where, Email.dns_checked_at.isnot(None))
           .order_by(Email.dns_checked_at.desc(), Email.id.desc()).limit(1))).mappings().first()
    count = func.count().label("amount")
    effective = _display_reason().label("reason_code")
    reasons = (await db.execute(select(effective, count)
               .where(where, bucket.in_(["risky","unsafe","error"]), Email.reason_code.isnot(None))
               .group_by(effective).order_by(count.desc(), effective).limit(5))).mappings().all()
    period = case((Email.verified_at >= now-timedelta(days=7), "recent"), else_="previous")
    results = (await db.execute(select(period.label("period"), bucket.label("result"), count)
               .where(where, Email.verified_at >= now-timedelta(days=14), Email.verified_at <= now)
               .group_by(period, bucket))).all()
    windows = {name: dict(safe=0, risky=0, unsafe=0) for name in ("recent","previous")}
    for name, result, amount in results:
        if result in windows[name]:
            windows[name][result] = amount
    return {"mx": mx, "dns": dns, "reasons": reasons, "windows": windows}


def _domain_overview(data, start):
    rows = data.values()
    metrics = {name: sum(row.get(field, 0) for row in rows) for name, field in (
        ("total_emails", "total_emails"), ("safe", "safe_count"), ("risky", "risky_count"),
        ("unsafe", "unsafe_count"), ("unknown", "unknown_count"), ("processing", "processing_count"), ("error", "error_count"),
    )}
    risks = [r["risk_percent"] for r in rows if r["classified"]]
    average = sum(risks) / len(risks) if risks else 0
    return DomainOverview(
        **metrics, total_domains=len(data),
        flagged_domains=sum(bool(r["disposable_count"] or r["role_based_count"] or r["catch_all_count"]) for r in rows),
        disposable_domains=sum(r["disposable_count"] > 0 for r in rows),
        catch_all_domains=sum(r["catch_all_count"] > 0 for r in rows),
        high_risk_domains=sum(r["verdict"] == "High Risk" for r in rows),
        no_mx_domains=sum(r["mx_status"] == "No MX" for r in rows),
        new_domains_count=sum(r["first_seen"] is not None and r["first_seen"] >= start for r in rows),
        average_risk_percent=round(average, 1),
        average_trust_score=round(100 - average) if risks else 0,
    )


@router.get("/domains/overview", response_model=DomainOverview)
@cached_read()
async def get_domains_overview(db: AsyncSession = Depends(get_db)):
    data = await report.snapshot(_report_rows)
    return await asyncio.to_thread(_domain_overview, data, _day_start(NEW_DOMAIN_DAYS, utc_now_naive()) - IST_OFFSET)


async def _legacy_rows(search, risk_filter, mx_status, flags, min_emails, sort_by, sort_order):
    data = await report.snapshot(_report_rows)
    # The original endpoint ignored unknown filter values.
    rows, _ = await asyncio.to_thread(
        report.report_view, data, search or "",
        risk_filter if risk_filter in DOMAIN_VERDICT_OPTIONS else "",
        mx_status if mx_status in DOMAIN_MX_STATUS_OPTIONS else "",
        flags if flags in DOMAIN_FLAG_OPTIONS else "",
        min_emails or 0, "", "", "", "", sort_by, sort_order, True,
    )
    return rows


def _legacy_item(row, with_trend, start):
    delta = row["trend"] if with_trend else None
    return {
        **row,
        "is_new": bool(row["first_seen"] and row["first_seen"] >= start),
        "risk_percent": round(row["risk_percent"] or 0, 1),
        "trust_score": round(100 * row["safe_count"] / row["classified"]) if row["classified"] else 0,
        "trend": None if not with_trend else (
            "up" if delta is not None and delta > TREND_DELTA_PCT else
            "down" if delta is not None and delta < -TREND_DELTA_PCT else "stable"
        ),
        "trend_delta_pct": round(delta, 1) if delta is not None else None,
    }


@router.get("/domains", response_model=PaginatedDomainsResponse)
@cached_read()
async def list_domains(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    search: str | None = Query(default=None),
    sort_by: str | None = Query(default=None),
    sort_order: str = Query(default=DEFAULT_SORT_ORDER),
    sort: str | None = Query(default=None),
    include_trend: bool = True,
    # FIX (audit #2): server-side filters, mirroring the DomainFilters UI.
    risk_filter: str | None = Query(default=None, description=f"One of {sorted(DOMAIN_VERDICT_OPTIONS)}"),
    mx_status: str | None = Query(default=None, description=f"One of {sorted(DOMAIN_MX_STATUS_OPTIONS)}"),
    flags: str | None = Query(default=None, description=f"One of {sorted(DOMAIN_FLAG_OPTIONS)}"),
    min_emails: int | None = Query(default=None, ge=0),
    db: AsyncSession = Depends(get_db),
):
    normalized_order = sort_order.lower() if sort_order else DEFAULT_SORT_ORDER
    if normalized_order not in ("asc", "desc"):
        normalized_order = DEFAULT_SORT_ORDER

    if sort_by and sort_by in SORTABLE_DOMAIN_FIELDS:
        resolved_sort_by = sort_by
        resolved_sort_order = normalized_order
    elif sort and sort in LEGACY_SORT_MAP:
        resolved_sort_by, resolved_sort_order = LEGACY_SORT_MAP[sort]
    else:
        resolved_sort_by, resolved_sort_order = DEFAULT_SORT_BY, DEFAULT_SORT_ORDER

    rows = await _legacy_rows(search, risk_filter, mx_status, flags, min_emails,
                              resolved_sort_by, resolved_sort_order)
    total = len(rows)
    start = _day_start(NEW_DOMAIN_DAYS, utc_now_naive()) - IST_OFFSET
    with_trend = include_trend or resolved_sort_by == "trend"
    items = [DomainStats(**_legacy_item(row, with_trend, start))
             for row in rows[(page-1)*size:page*size]]

    return PaginatedDomainsResponse(
        items=items,
        total=total,
        page=page,
        size=size,
        pages=(total + size - 1) // size,
        sort_by=resolved_sort_by,
        sort_order=resolved_sort_order,
    )


@router.get("/domains/export")
async def export_domains(
    sort_by: str = Query("domain"),
    sort_order: str = Query("asc"),
    search: str | None = Query(default=None),
    risk_filter: str | None = Query(default=None),
    mx_status: str | None = Query(default=None),
    flags: str | None = Query(default=None),
    min_emails: int | None = Query(default=None, ge=0),
    db: AsyncSession = Depends(get_db),
):
    """FIX (audit #8): real full export respecting the current search/filters
    - not just whatever 20 rows happened to be on the current page."""
    if sort_by not in SORTABLE_DOMAIN_FIELDS or sort_order not in ("asc", "desc"):
        raise HTTPException(422, "Invalid sort column or order")
    rows = await _legacy_rows(search, risk_filter, mx_status, flags, min_emails, sort_by, sort_order)
    fields = ["domain", "verdict", "total_emails", "safe_count", "risky_count", "unsafe_count", "unknown_count",
              "disposable_count", "role_based_count", "catch_all_count", "risk_percent",
              "trust_score", "mx_status", "first_seen"]
    start = _day_start(NEW_DOMAIN_DAYS, utc_now_naive()) - IST_OFFSET
    items = (_legacy_item(row, False, start) for row in rows)
    return StreamingResponse(report.csv_rows(items, fields), media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=domains-export.csv"})


@router.post("/domains/delete")
async def bulk_delete_domains(
    payload: dict = Body(...),
    db: AsyncSession = Depends(get_db),
):
    """FIX (audit #3): "Delete Selected" on the Domains page previously called
    an empty function - no API existed. Domains are aggregated LIVE from the
    Email table (see module docstring further up: Domain rows are only ever
    touched for mx_records caching), so "deleting a domain" means deleting
    every Email row under it, plus its Domain cache row if present."""
    domains = payload.get("domains") or []
    if not isinstance(domains, list) or not domains:
        raise HTTPException(status_code=400, detail="Provide a non-empty 'domains' list")

    domains = sorted({d.strip().lower() for d in domains if isinstance(d, str) and d.strip()})
    if not domains:
        raise HTTPException(status_code=400, detail="No valid domain names provided")

    email_result = await db.execute(delete(Email).where(Email.domain.in_(domains)))
    await db.execute(delete(SmtpRetryQueue).where(SmtpRetryQueue.domain.in_(domains)))
    await prune_domains(db, domains)
    log_event(db, "Workspace", "domains.deleted", f"{len(domains)} domains, {email_result.rowcount} addresses")
    await db.commit()
    drop_workspace_reads()
    bulk_dns.invalidate(domains=set(domains))

    return {
        "message": "deleted",
        "domains": domains,
        "emails_deleted": email_result.rowcount,
    }


@router.delete("/emails")
@router.delete("/emails/{email:path}")
async def delete_email(
    email: str,
    db: AsyncSession = Depends(get_db),
):
    existing = (await db.execute(select(Email).where(Email.email == email).with_for_update())).scalar_one_or_none()

    if not existing:
        raise HTTPException(status_code=404, detail="Email not found")

    domain = getattr(existing, "domain", None)
    await db.delete(existing)
    await db.flush()
    await db.execute(delete(SmtpRetryQueue).where(SmtpRetryQueue.email == email))
    if domain:
        await prune_domains(db, [domain])
    log_event(db, "Workspace", "address.deleted")
    await db.commit()
    drop_workspace_reads()
    if domain:
        bulk_dns.invalidate(domains={domain})
    return {"message": "deleted", "email": email}
