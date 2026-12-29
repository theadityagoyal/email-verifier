from datetime import timedelta
from sqlalchemy import case, func, select
from services.dashboard_cache import cached_read
from models.tenant import current_org
from models.models import Email, EmailStatus
from utils.status_buckets import email_bucket_case as bucket_case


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

IST_OFFSET = timedelta(hours=5, minutes=30)


def _day_start(days, now):
    return (now + IST_OFFSET).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)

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
