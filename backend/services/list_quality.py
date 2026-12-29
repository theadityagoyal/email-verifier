"""First-pass findings and current exclusions for a completed upload."""
from sqlalchemy import case, exists, func, select

from models.models import DeliveryFeedback, Email, JobResult
from models.operations import Suppression
from services.controls import BLOCKING

# Keep in sync with the exact-match suggestions in domainSuggestion.js.
TYPO_DOMAINS = """
gamil.com gmial.com gmai.com gmal.com gmaill.com gmail.con gmail.cmo gmail.com.com
yaho.com yahooo.com yhaoo.com yahoo.con yahoo.cmo
outlok.com outllook.com outloook.com outlook.con outlook.cmo
hotmial.com hotmai.com hotmal.com hotmil.com hotmail.con hotmail.cmo
iclod.com icluod.com icloud.con icloud.cmo
""".split()


def quality_query(job_id, scope=None):
    live = scope is not None
    row = Email if live else JobResult
    bucket = row.verdict if live else row.bucket
    domain = func.lower(func.substr(row.email, func.instr(row.email, "@") + 1))

    def listed(target, reason=None):
        stmt = select(Suppression.id).where(
            Suppression.organization_id == row.organization_id, Suppression.target == target)
        if reason:
            stmt = stmt.where(Suppression.reason == reason)
        return exists(stmt)

    def reported(outcomes):
        if live:
            return exists(select(DeliveryFeedback.id).where(
                DeliveryFeedback.organization_id == Email.organization_id,
                DeliveryFeedback.email_id == Email.id, DeliveryFeedback.outcome.in_(outcomes)))
        return exists(select(DeliveryFeedback.id).join(Email, Email.id == DeliveryFeedback.email_id)
                      .where(Email.organization_id == row.organization_id, Email.email == row.email,
                             DeliveryFeedback.organization_id == row.organization_id,
                             DeliveryFeedback.outcome.in_(outcomes)))

    def count_if(condition, label):
        return func.sum(case((condition, 1), else_=0)).label(label)

    blocked = listed(row.email) | listed(domain) | reported(BLOCKING)
    bounce = listed(row.email, "hard_bounce") | reported(["hard_bounce"])
    disposable = row.disposable if live else row.payload["disposable"].as_boolean()
    limited = (row.reason_code if live else row.payload["reason_code"].as_string()) == "SMTP_RATE_LIMITED"
    return select(
        bucket.label("bucket"), func.count().label("addresses"),
        count_if(blocked, "suppressed"), count_if(bounce, "hard_bounces"),
        count_if(domain.in_(TYPO_DOMAINS), "typos"),
        count_if(disposable.is_(True), "disposable"),
        count_if(limited, "limited"),
    ).where(scope if live else row.job_id == job_id).group_by(bucket)


async def quality_summary(db, job, scope=None):
    rows = (await db.execute(quality_query(job.job_id, scope))).mappings().all()
    counts = {r.bucket: r.addresses for r in rows}
    total = sum(counts.values())
    findings = {key: sum(int(r[key]) for r in rows)
                for key in ("suppressed", "hard_bounces", "typos", "disposable", "limited")}
    safe = sum(r.addresses - int(r.suppressed) for r in rows if r.bucket == "safe")
    return dict(source="current" if scope is not None else "first_pass", original=job.total,
                name=job.file_name, total=total, counts=counts, duplicates=job.duplicate_emails_removed,
                coverage=round(100*sum(counts.get(k, 0) for k in ("safe", "risky", "unsafe"))/max(total, 1), 1),
                safe_share=round(100*counts.get("safe", 0)/max(total, 1), 1),
                quality_score=round(100*safe/max(total, 1), 1), **findings)
