"""Count immutable upload checkpoints once and read only new rows on later polls."""
from collections import OrderedDict

from sqlalchemy import and_, func, or_, select

from models.models import Email, JobResult
from models.tenant import current_org

# Accessed on the API loop only. JobResult inserts are serialized by the Job
# row lock and committed with processed, so ids increase within each job.
_checkpoints = OrderedDict()
_MAX_JOBS = 2048


def forget_upload(job_id):
    _checkpoints.pop((current_org.get(), job_id), None)


async def job_bucket_counts(db, jobs):
    org = current_org.get()
    totals = {job.job_id: job.processed for job in jobs}
    counts = {key: {} for key in totals}
    cursors = {}
    cold = []
    incremental = []
    for key, processed in totals.items():
        cached = _checkpoints.get((org, key))
        if not cached or cached[0] > processed:
            cold.append(key)
            continue
        _checkpoints.move_to_end((org, key))
        previous, last_id, buckets = cached
        counts[key] = buckets.copy()
        if previous < processed:
            incremental.append(and_(JobResult.job_id == key, JobResult.id > last_id))

    if cold:
        incremental.append(JobResult.job_id.in_(cold))
    if incremental:
        stmt = (select(JobResult.job_id, JobResult.bucket, func.count(), func.max(JobResult.id))
                .where(or_(*incremental)).group_by(JobResult.job_id, JobResult.bucket))
        for key, bucket, amount, last_id in (await db.execute(stmt)).all():
            counts[key][bucket] = counts[key].get(bucket, 0) + amount
            cursors[key] = max(cursors.get(key, 0), last_id)
        for key, last_id in cursors.items():
            if sum(counts[key].values()) == totals[key]:
                _checkpoints[org, key] = (totals[key], last_id, counts[key].copy())
                _checkpoints.move_to_end((org, key))
                if len(_checkpoints) > _MAX_JOBS:
                    _checkpoints.popitem(last=False)

    # Pre-checkpoint uploads use mutable Email rows. Never cache their counts.
    legacy = [key for key in cold if not counts[key]]
    if legacy:
        # The generated verdict already includes disposable and catch-all overrides.
        bucket = Email.verdict
        stmt = (select(Email.job_id, bucket, func.count(Email.id))
                .where(Email.job_id.in_(legacy)).group_by(Email.job_id, bucket))
        for key, name, amount in (await db.execute(stmt)).all():
            counts[key][name] = amount
    return counts
