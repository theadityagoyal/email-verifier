"""Exercise the real bulk workers and MySQL with simulated DNS and mailbox replies."""
import json
import logging
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import func, select

from models.database import SyncSessionLocal, sync_engine
from models.identity import organizations
from models.models import Job, JobStatus, SmtpRetryQueue
from models.tenant import organization_scope
from services import bulk_dns, email_service
from tasks.bulk_processor import process_bulk_job_sync
from utils.executor import init_executor, shutdown_executor
from utils.logging import configure_logging
from utils.timezone import utc_now_naive
from validators.smtp_validator import SmtpOutcome, SmtpResult


async def dns(domain):
    return bulk_dns.DnsRecords(True, ("smtp.google.com",), True, True, utc_now_naive())


async def mailbox(email, mx_records):
    if int(email.split("@")[0][4:]) < 6500:
        return SmtpResult(SmtpOutcome.RATE_LIMITED, 0, "", False, False, {
            "stage": "queue", "reason": "rate_cooldown", "remaining_seconds": 300,
            "provider": "Google", "replies": []})
    return SmtpResult(SmtpOutcome.VALID, 250, "", False, False, {"provider": "Google"})


def main():
    url = sync_engine.url
    if (url.host, url.database, url.port) != ("127.0.0.1", "verifier_ci", 33679):
        raise SystemExit("Use only the disposable MySQL instance on localhost:33679/verifier_ci")
    configure_logging()
    logging.getLogger().setLevel(logging.ERROR)
    job_id = uuid4().hex
    addresses = [f"user{i}@example.org" for i in range(10000)]
    with sync_engine.begin() as conn:
        org = conn.execute(organizations.insert().values(slug=job_id, name="Queue benchmark")).inserted_primary_key[0]
    with organization_scope(org), patch.object(email_service, "_lookup_dns", dns), \
            patch.object(email_service, "async_verify_smtp", mailbox), \
            patch.object(email_service, "is_disposable", lambda _: False):
        with SyncSessionLocal() as db:
            db.add(Job(job_id=job_id, total=len(addresses), status=JobStatus.pending,
                       file_name="synthetic.csv", force_fresh=True))
            db.commit()
        init_executor(10)
        start = perf_counter()
        try:
            process_bulk_job_sync(job_id, "synthetic.csv", prepared=(addresses, 0))
        finally:
            shutdown_executor()
        with SyncSessionLocal() as db:
            job = db.scalar(select(Job).where(Job.job_id == job_id))
            waiting = db.scalar(select(func.count()).select_from(SmtpRetryQueue).where(
                SmtpRetryQueue.job_id == job_id, SmtpRetryQueue.attempt == 0,
                SmtpRetryQueue.status == "pending"))
            print(json.dumps(dict(simulated=True, seconds=round(perf_counter() - start, 2),
                processed=job.processed, safe=job.verified, waiting=waiting, dns_saved=job.dns_checks_saved)))
            assert job.status == JobStatus.completed and job.processed == len(addresses)
            assert waiting == 6500 and job.verified == 3500


if __name__ == "__main__":
    main()
