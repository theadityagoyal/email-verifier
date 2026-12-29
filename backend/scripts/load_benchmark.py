"""Synthetic load check on a disposable, migrated local MySQL instance."""
import asyncio
import json
from time import perf_counter
from utils.logging import configure_logging
from uuid import uuid4

from sqlalchemy import insert, select
from models.database import api_engine, ApiSession
from models.identity import organizations
from models.models import Email, Job, JobResult
from models.tenant import organization_scope
from services.controls import export_policy
from services.benchmark import benchmark
from services.list_quality import quality_summary
from api.v1.endpoints.email_reports import _csv_export
from api.v1.endpoints.dashboard_common import _counts
from utils.timezone import utc_now_naive
from validators.syntax_validator import canonical_email, validate_syntax

SIZE = 100_000


async def run():
    url = api_engine.url
    if (url.host, url.database, url.port) != ("127.0.0.1", "verifier_ci", 33679):
        raise SystemExit("Requires localhost:33679/verifier_ci")
    configure_logging()
    key = uuid4().hex
    stats = {"addresses": SIZE}
    start = perf_counter()

    def mark(name):
        nonlocal start
        stats[name] = round(perf_counter() - start, 3)
        print(name, stats[name], flush=True)
        start = perf_counter()

    async with api_engine.begin() as conn:
        org = (await conn.execute(insert(organizations).values(slug="bench"+key, name="Load test"))).lastrowid
    with organization_scope(org):
        async with ApiSession() as db:
            now = utc_now_naive()
            job = Job(job_id=key, file_name="synthetic.csv", status="completed", total=SIZE)
            db.add(job)
            await db.flush()
            for offset in range(0, SIZE, 1000):
                addresses, results = [], []
                for i in range(offset, offset+1000):
                    domain = f"domain{i%1000}.example.org"
                    email = canonical_email(f"contact{i}@{domain}")
                    assert validate_syntax(email)[0]
                    unknown = i%5 == 0
                    provider = ("Google", "Microsoft 365", "Yahoo")[i%3]
                    reason = "SMTP_RATE_LIMITED" if unknown else "MAILBOX_CONFIRMED"
                    addresses.append(dict(organization_id=org, email=email, domain=domain, job_id=key,
                        verified_at=now, status="uncertain" if unknown else "verified", reason_code=reason,
                        smtp_diagnostics={"provider":provider}))
                    results.append(dict(organization_id=org, job_id=key, email=email,
                        bucket="unknown" if unknown else "safe", payload={"reason_code":reason, "disposable":False}))
                await db.execute(insert(Email.__table__), addresses)
                await db.execute(insert(JobResult.__table__), results)
            await db.commit()
            mark("validate_and_seed_seconds")
            assert (await _counts(db=db))[0] == SIZE
            mark("dashboard_seconds")
            report = await quality_summary(db, job)
            assert report["limited"] == 20000 and report["quality_score"] == 80
            mark("quality_seconds")
            data = await benchmark(db)
            assert sum(p["checked"] for p in data["providers"].values()) == SIZE
            mark("benchmark_seconds")
            response = await _csv_export(db, export_policy(select(Email.email), None, "safe"),
                                         ["email"], lambda email: {"email":email}, "safe.csv", True)
            lines = 0
            async for chunk in response.body_iterator:
                lines += chunk.count(chr(10))
            assert lines == 80001
            mark("safe_csv_seconds")
            stats["safe_rows"] = lines - 1
    print(json.dumps(stats))


if __name__ == "__main__":
    async def main():
        try:
            await run()
        finally:
            await api_engine.dispose()
    asyncio.run(main())
