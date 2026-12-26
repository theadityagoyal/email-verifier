"""Tenant-scoped retry progress. Queue completion is separate from delivery."""
from datetime import timedelta
from math import ceil

from sqlalchemy import case, func, select

from models.models import SmtpRetryQueue as Q
from utils.config import settings
from utils.timezone import utc_now_naive
from validators.smtp_policy import budget_for, retry_lane
from validators.smtp_providers import detect_provider


def retry_summary(rows, now, paused, slots, interval, lane_slots=None):
    providers = {}
    pending = finished = exhausted = superseded = recent = 0
    latest_wait = 0
    lanes = {}
    for host, state, count, due, earliest, latest, exits in rows:
        if state == "superseded":
            superseded += count
            continue
        if state in ("completed", "failed"):
            finished += count
            exhausted += count if state == "failed" else 0
            recent += int(exits or 0)
            continue
        if state != "pending":
            continue
        pending += count
        lane = retry_lane(host)
        lanes[lane] = lanes.get(lane, 0) + count
        name = detect_provider(host)
        row = providers.setdefault(name, dict(provider=name, pending=0, due=0,
            cooling=0, eligible=0, next_seconds=None))
        cooldown = budget_for(host).pause_seconds()
        row["pending"] += count
        row["due"] += int(due)
        row["cooling"] += count if cooldown else 0
        if not paused and not cooldown:
            row["eligible"] += int(due)
        wait = max(cooldown, 0, ceil((earliest - now).total_seconds()))
        latest_wait = max(latest_wait, cooldown, ceil((latest - now).total_seconds()))
        if not paused and (row["next_seconds"] is None or row["next_seconds"] > wait):
            row["next_seconds"] = wait
    # Lower bound for one turn at the configured global capacity. Long backoffs,
    # competing workspaces and further deferrals can extend this substantially.
    minimum = max(latest_wait, max(0, ceil(pending / slots) - 1) * interval)
    for count in lanes.values():
        minimum = max(minimum, (ceil(count / (lane_slots or slots)) - 1) * interval)
    estimate = None
    if pending and not paused and recent >= 5 and not any(p["cooling"] for p in providers.values()):
        estimate = max(minimum, ceil(pending * 900 / recent))
    return dict(pending=pending, finished=finished, exhausted=exhausted,
                superseded=superseded, recent_finished=recent, paused=paused,
                minimum_seconds=None if paused else minimum, eta_seconds=estimate,
                providers=sorted(providers.values(), key=lambda p: (-p["pending"], p["provider"])))


async def job_retry_progress(db, job_id):
    from tasks.retry_scheduler import MAX_INFLIGHT_RETRIES, POLL_INTERVAL, MAX_CONCURRENT_RETRIES
    now = utc_now_naive()
    rows = (await db.execute(select(Q.mx_host, Q.status, func.count(),
        func.sum(case((Q.next_retry_at <= now, 1), else_=0)),
        func.min(Q.next_retry_at), func.max(Q.next_retry_at),
        func.sum(case((Q.updated_at >= now - timedelta(minutes=15), 1), else_=0)))
        .where(Q.job_id == job_id).group_by(Q.mx_host, Q.status))).all()
    return retry_summary(rows, now, settings.SMTP_CHECKS_PAUSED or not settings.SMTP_RETRY_ENABLED,
                         MAX_INFLIGHT_RETRIES, POLL_INTERVAL, MAX_CONCURRENT_RETRIES)
