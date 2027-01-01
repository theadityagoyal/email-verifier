import asyncio
from services import domain_report as report
from datetime import timedelta
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import and_, case, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from services.dashboard_cache import cached_read, live_revisions, report_day
from models.tenant import organization_id
from . import auth
from models.database import get_db
from models.models import Email, Job, JobStatus, SmtpRetryQueue
from schemas.schemas import DashboardStats, FlaggedOverview, DomainSummary
from utils.status_buckets import email_bucket_case as bucket_case
from utils.timezone import utc_now_naive
from . import domain_reports, email_reports, record_deletion
from .dashboard_common import (
    ALL_STATUSES, DAY_TREND_HOURS, IST_OFFSET, LOW_SAMPLE_THRESHOLD,
    MAX_REASONABLE_PROCESSING_SECONDS, PROCESSING_TIME_WINDOW_HOURS,
    RISK_HEALTHY_MAX, RISK_WATCH_MAX, SPEED_WINDOW_MINUTES, TREND_DELTA_PCT,
    _counts, _day_start,
)
# Preserve the dashboard import surface for existing callers.
from models.models import EmailStatus as EmailStatus
from .domain_reports import _domain_overview, _legacy_item, _report_rows, _verdict, domain_report
from .email_reports import (
    _csv_export, _email_order, _email_query, _email_row, _summarize_emails,
    _upload_addresses, email_rows,
)
from .record_deletion import bulk_delete_domains, delete_email

__all__ = [
    "router", "EmailStatus", "RISK_HEALTHY_MAX", "RISK_WATCH_MAX", "LOW_SAMPLE_THRESHOLD",
    "_domain_overview", "_legacy_item", "_report_rows", "_verdict", "domain_report",
    "_csv_export", "_email_order", "_email_query", "_email_row", "_summarize_emails",
    "_upload_addresses", "email_rows", "bulk_delete_domains", "delete_email",
]

router = APIRouter(tags=["Dashboard"])


@router.get("/dashboard/live")
async def live_status(response: Response, db: AsyncSession = Depends(get_db), key=Depends(auth.require_session)):
    """One tenant-scoped read. No report aggregation, job payloads or address scans."""
    from validators.smtp_policy import provider_health
    org = organization_id()
    profile = auth.sessions.get(key, ({},))[0]
    response.headers["Cache-Control"] = "private, no-store"
    # Read tokens first so a concurrent commit is always visible by the next poll.
    versions = live_revisions(org)
    admin = profile.get("role") == "admin"
    if not admin:
        for scope in ("usage", "keys", "activity", "members", "plan"):
            versions.pop(scope, None)
    running = select(Job.id).where(Job.organization_id == org,
                                   Job.status.in_([JobStatus.pending, JobStatus.processing])).exists()
    queue = SmtpRetryQueue
    earliest = (select(queue.next_retry_at)
                .where(queue.organization_id == org, queue.status == "pending")
                .order_by(queue.next_retry_at).limit(1).scalar_subquery())
    active, due = (await db.execute(select(running, earliest))).one()
    versions["day"] = report_day()
    versions["due"] = due is not None and due <= utc_now_naive()
    cooling = False
    if admin and auth.is_platform_admin(profile):
        from services.monitoring import monitor
        from models.database import api_engine
        metrics = monitor.snapshot()
        versions["operations"] = [
            metrics["uptime_seconds"] // 60, metrics["active"], api_engine.pool.checkedout(),
            metrics["running_reports"], metrics["waiting_reports"],
            metrics["counters"].get("http_5xx", 0), metrics["counters"].get("slow_requests", 0)]
        # A changing countdown is not a new revision. Clients tick it locally.
        signals = provider_health()
        versions["health"] = [[p["provider"], p["blocked"], p["rate_limits"], p["slowdown"],
                               p["reason"], p["remaining_seconds"] > 0] for p in signals]
        cooling = any(p["remaining_seconds"] for p in signals)
    return {"active": bool(active), "pending": due is not None, "cooling": cooling, "versions": versions}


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



@router.get("/dashboard/summary")
@cached_read()
async def verification_summary(db: AsyncSession = Depends(get_db)):
    total, _, _, trust, _, _ = await _counts(db=db)
    _, average, _ = await _compute_speed_and_processing_time(db)
    return {"total_emails": total, "trust_score": trust, "avg_processing_time_ms": average}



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

router.include_router(email_reports.router)
router.include_router(domain_reports.router)
router.include_router(record_deletion.router)
