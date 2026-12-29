"""Workspace aggregates only. Never export contacts or SMTP transcripts."""
from datetime import timedelta

from sqlalchemy import case, func, select

from models.models import Email, DeliveryFeedback
from utils.timezone import utc_now_naive


def percentage(n, total):
    return round(100 * int(n) / total, 2) if total else None


async def benchmark(db, days=30):
    now = utc_now_naive()
    start = now - timedelta(days=days)
    raw = Email.smtp_diagnostics["provider"].as_string()
    provider = case((raw.in_(["Google", "Google Workspace"]), "Google"),
                    (raw.in_(["Microsoft 365", "Outlook.com", "Microsoft"]), "Microsoft"),
                    (raw == "Yahoo", "Yahoo"), else_="Other or missing")

    def count(condition):
        return func.sum(case((condition, 1), else_=0))

    rows = await db.execute(select(provider, func.count(), count(Email.verdict == "unknown"),
        count(Email.reason_code == "SMTP_RATE_LIMITED"), count((Email.verdict == "unknown") &
            (Email.smtp_diagnostics["reason"].as_string() == "provider_paused")), func.max(Email.verified_at))
        .where(Email.verified_at.between(start, now), Email.verdict != "processing")
        .group_by(provider))
    groups = {name: dict(checked=0, unknown=0, limited=0, paused=0, unknown_pct=None, latest=None)
              for name in ("Google", "Microsoft", "Yahoo")}
    for name, total, unknown, limited, paused, latest in rows:
        groups[name] = dict(checked=total, unknown=int(unknown), limited=int(limited), paused=int(paused),
                            unknown_pct=percentage(unknown, total), latest=latest.isoformat()+"Z")
    f = DeliveryFeedback
    pairs = dict.fromkeys(["safe_delivered", "safe_hard_bounce", "unsafe_delivered", "unsafe_hard_bounce"], 0)
    for verdict, outcome, n in await db.execute(select(f.verdict, f.outcome, func.count())
            .where(f.recorded_at.between(start, now), f.verdict.in_(["safe", "unsafe"]),
                   f.outcome.in_(["delivered", "hard_bounce"])).group_by(f.verdict, f.outcome)):
        pairs[verdict+"_"+outcome] = n
    total = sum(pairs.values())
    return dict(as_of=now.isoformat()+"Z", days=days, providers=groups, outcomes=pairs,
                comparable=total, agreement_pct=percentage(pairs["safe_delivered"]+pairs["unsafe_hard_bounce"], total),
                safe_bounce_pct=percentage(pairs["safe_hard_bounce"], pairs["safe_delivered"]+pairs["safe_hard_bounce"]))
