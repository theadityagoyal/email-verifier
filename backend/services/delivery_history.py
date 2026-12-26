"""Reported delivery history stays separate from a live SMTP verdict."""
from datetime import timedelta

from sqlalchemy import select, func, case
from models.models import DeliveryFeedback as Feedback, Domain, Email
from services.assessment import assess
from utils.timezone import utc_now_naive
from validators.smtp_providers import detect_provider


def provider_for(trace, hosts):
    trace = trace or {}
    if trace.get("provider") and trace["provider"] != "Other":
        return trace["provider"], "smtp" if trace.get("replies") else "mx"
    route = trace.get("mx_route") or hosts or []
    if route:
        provider = detect_provider(route[0])
        if provider != "Other":
            return provider, "mx"
    return None, None


async def enrich_rows(db, records, items):
    if not records:
        return items
    domains = {r.domain for r in records if r.domain and r.mx_found and not r.smtp_diagnostics}
    routes = dict((await db.execute(select(Domain.domain, Domain.mx_records)
                                    .where(Domain.domain.in_(domains)))).all()) if domains else {}
    # One aggregate per visible address, even after many reports.
    def total(outcome):
        return func.sum(case((Feedback.outcome == outcome, 1), else_=0)).label(outcome)

    counts = (select(Feedback.email_id, func.max(Feedback.checked_at).label("checked_at"),
                     total("delivered"), total("hard_bounce"), total("soft_bounce"),
                     total("complaint"), total("trap_report"))
              .where(Feedback.outcome != "clear", Feedback.email_id.in_([r.id for r in records]),
                     Feedback.recorded_at >= utc_now_naive() - timedelta(days=30))
              .group_by(Feedback.email_id).subquery())
    recent = await db.execute(select(Feedback, counts.c.delivered, counts.c.hard_bounce, counts.c.soft_bounce,
                                     counts.c.complaint, counts.c.trap_report)
                              .join(counts, (Feedback.email_id == counts.c.email_id) &
                                            (Feedback.checked_at == counts.c.checked_at)))
    history = {event.email_id: dict(
        latest=event.outcome, recorded_at=event.recorded_at, checked_at=event.checked_at,
        delivered=int(delivered), hard_bounce=int(hard), soft_bounce=int(soft),
        complaint=int(complaints), trap_report=int(traps))
        for event, delivered, hard, soft, complaints, traps in recent}
    stats = await db.execute(select(Email.domain, func.count(), total("hard_bounce"))
        .join(Feedback, Feedback.email_id == Email.id)
        .where(Email.domain.in_({r.domain for r in records}), Feedback.outcome.in_(["delivered", "hard_bounce"]),
               Feedback.recorded_at >= utc_now_naive() - timedelta(days=30)).group_by(Email.domain))
    by_domain = {domain: (count, int(hard)) for domain, count, hard in stats}
    from models.operations import Suppression
    targets = {target for r in records if getattr(r, "email", None) for target in (r.email, r.domain) if target}
    excluded = set((await db.scalars(select(Suppression.target).where(
        Suppression.target.in_(targets)))).all()) if targets else set()
    for row, item in zip(records, items):
        item.mail_provider, item.provider_source = provider_for(row.smtp_diagnostics, routes.get(row.domain))
        item.delivery_history = history.get(row.id)
        item.assessment = assess(item, item.delivery_history, by_domain.get(row.domain))
        if excluded and (row.email in excluded or row.domain in excluded):
            item.assessment.update(action="hold", delivery_score=0)
            item.assessment["reasons"].append("suppressed")
    return items


async def provider_metrics(db):
    # Count only explicitly reported outcomes. Soft bounces are inconclusive.
    rows = await db.execute(select(Feedback.provider, Feedback.verdict, Feedback.outcome, func.count())
        .where(Feedback.outcome != "clear", Feedback.recorded_at >= utc_now_naive() - timedelta(days=30))
        .group_by(Feedback.provider, Feedback.verdict, Feedback.outcome).order_by(Feedback.provider))
    groups = {}
    for provider, verdict, outcome, count in rows:
        group = groups.setdefault(provider, dict(provider=provider, reports=0, delivered=0,
            hard_bounce=0, soft_bounce=0, complaint=0, trap_report=0, safe_bounced=0, unsafe_delivered=0,
            comparable=0, matched=0))
        group["reports"] += count
        group[outcome] += count
        if verdict in ("safe", "unsafe") and outcome in ("delivered", "hard_bounce"):
            group["comparable"] += count
            if (verdict == "safe") == (outcome == "delivered"):
                group["matched"] += count
            else:
                group["safe_bounced" if verdict == "safe" else "unsafe_delivered"] += count
    return list(groups.values())
