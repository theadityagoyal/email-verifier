"""
Delayed retry scheduler for temporary network and SMTP failures.

Polls the smtp_retry_queue table every ~30s, claims (leases) pending rows whose
next_retry_at <= now, and re-verifies them via SMTP. Uses the existing
ThreadPoolExecutor + per-thread event loop pattern (same as bulk_processor.py)
so it runs entirely within the FastAPI process — no Celery, no APScheduler,
no extra dependencies.

Flow per retry:
  0) CLAIM: rows are leased in the poll loop BEFORE submit — next_retry_at is
     pushed LEASE_SECONDS into the future inside the same transaction that
     fetched them. Without this, status stays 'pending' and the same oldest
     BATCH_SIZE rows get re-picked every cycle (head-of-line blocking). If a
     worker crashes/hangs, the row simply becomes due again after the lease.
  1) Acquire per-email verification lock (utils/verification_lock.py) —
     prevents concurrent verifications (original job + retry + manual re-check)
  2) Re-run SMTP against stored mx_host first; if connection error, fall back
     to next MX from stored mx_records
  3) If still transient and attempt < max_attempts:
        attempt += 1
        next_retry_at = now + min(INITIAL_DELAY * MULTIPLIER^(attempt-1), MAX_DELAY)
        status = 'pending'
  4) Else if final outcome (VALID/INVALID/CATCH_ALL/etc):
        upsert final result to emails table, mark queue row 'completed'
  5) Else (max attempts exhausted):
        upsert final 'greylisted_unconfirmed' to emails table, mark queue row 'failed'
  6) Unexpected exception: log it, and re-queue with backoff if attempts remain
     (only mark 'failed' when attempts are exhausted).

Concurrency: a module-level threading.BoundedSemaphore limits concurrent retry
verifications. asyncio primitives are NOT used for this because every executor
thread owns its own event loop and asyncio primitives are not cross-loop safe.

All retries fire for ANY verification source (single API, external API, bulk)
because they are enqueued from verify_email() itself.
"""

import asyncio
from contextvars import copy_context
from models.tenant import organization_id, organization_ids, organization_scope
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import List, Optional

from sqlalchemy import select, update, func
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import AsyncSessionLocal
from models.models import SmtpRetryQueue, Email
from validators.smtp_policy import needs_retry, budget_for, retry_lane
from validators.smtp_providers import mx_route
from validators.smtp_validator import async_verify_smtp, SmtpOutcome, SmtpResult
from validators.dns_validator import optional_record, async_get_spf_record, async_get_dmarc_record
from validators.score_calculator import (
    calculate_score,
    determine_status,
    determine_sub_status,
    determine_confidence,
    determine_reason_code,
)
from validators.disposable_checker import is_disposable
from validators.syntax_validator import is_role_based, wire_domain
from services.domain_service import async_upsert_email, async_upsert_domain
from utils.config import settings
from utils.logging import get_logger
from utils.timezone import utc_now_naive
from utils.verification_lock import email_lock_manager
from utils.executor import get_executor

logger = get_logger(__name__)

# How many rows to pick up per polling cycle (upper bound — actual fetch size
# is also capped by free in-flight capacity, see MAX_INFLIGHT_RETRIES).
BATCH_SIZE = 50

# Polling interval in seconds.
POLL_INTERVAL = 5
RECOVERY_INTERVAL = 30

# Max concurrent retry verifications (subset of executor workers).
# Conservative while draining a large backlog concentrated on a few MX hosts.
MAX_CONCURRENT_RETRIES = 2

# Max retry tasks submitted-but-not-finished at any time (running + waiting on
# the semaphore). The executor is SHARED with bulk jobs, so this keeps retries
# from flooding its FIFO queue / starving bulk work, and keeps queue wait well
# below LEASE_SECONDS.
MAX_INFLIGHT_RETRIES = 4

# Lease duration: a claimed row is hidden from the poller this long. If the
# worker crashes/hangs the row becomes due again automatically afterwards.
LEASE_SECONDS = 15 * 60

_retry_scheduler_thread: Optional[threading.Thread] = None
_retry_scheduler_stop = threading.Event()

# Cross-thread concurrency limiter (NOT asyncio — each executor thread has its
# own event loop, asyncio primitives are not cross-loop safe).
_retry_sem = threading.BoundedSemaphore(MAX_CONCURRENT_RETRIES)

# Count of submitted-but-not-finished retry tasks.
_inflight = 0
_inflight_lock = threading.Lock()


_last_lane = {}
# The scheduler is single-threaded and rotates organizations. A recovering
# provider shares one slot across all workspaces, not one slot per tenant.
_recovery_after = {}



def _provider_order(routes, previous):
    """One turn per eligible provider, oldest due route first within each turn."""
    lanes = {}
    for host, oldest in routes:
        if budget_for(host).pause_seconds():
            continue
        lane = retry_lane(host)
        lanes.setdefault(lane, []).append(host)
    names = sorted(lanes)
    if previous is not None:
        names = [n for n in names if n > previous] + [n for n in names if n <= previous]
    return [(name, lanes[name]) for name in names]


async def _fetch_due_retries(db: AsyncSession, limit: int = BATCH_SIZE) -> List[SmtpRetryQueue]:
    now = utc_now_naive()
    q = SmtpRetryQueue
    due = (q.status == "pending", q.next_retry_at <= now)
    # Inspect all due routes, not just the oldest page of one provider.
    routes = (await db.execute(select(q.mx_host, func.min(q.next_retry_at))
        .where(*due).group_by(q.mx_host).order_by(func.min(q.next_retry_at), q.mx_host))).all()
    org = organization_id()
    # Defer paused hosts without charging attempts or leasing their rows.
    paused = {}
    for host, _ in routes:
        delay = budget_for(host).pause_seconds()
        if delay:
            paused.setdefault(int(delay) + 1, []).append(host)
    for seconds, hosts in paused.items():
        await db.execute(update(q).where(*due, q.mx_host.in_(hosts))
                         .values(next_retry_at=now + timedelta(seconds=seconds)))
    lanes = _provider_order(routes, _last_lane.get(org))
    selected = []
    for i, (name, hosts) in enumerate(lanes):
        remaining = limit - len(selected)
        if remaining <= 0:
            break
        quota = max(1, remaining // (len(lanes) - i))
        # After throttling, allow just one retry per cycle until recovery.
        recovering = any(budget_for(host).reduced() for host in hosts)
        if recovering:
            if time.monotonic() < _recovery_after.get(name, 0):
                continue
            quota = 1
        else:
            quota = min(quota, MAX_CONCURRENT_RETRIES)
        records = (await db.scalars(select(q).where(*due, q.mx_host.in_(hosts))
            .order_by(q.next_retry_at, q.id).limit(quota)
            .with_for_update(skip_locked=True))).all()
        if records:
            if recovering:
                _recovery_after[name] = time.monotonic() + RECOVERY_INTERVAL
            selected.extend(records)
            _last_lane[org] = name
    return selected


async def _claim_due_retries(limit: int) -> List[SimpleNamespace]:
    """
    Fetch due rows AND lease them in the same transaction.

    Rows are copied into plain SimpleNamespace objects BEFORE commit, because
    commit expires ORM attributes (and the session is closed afterwards).
    next_retry_at is pushed LEASE_SECONDS ahead so the next poll cycle does not
    pick the same rows again. No new status / migration needed.
    """
    async with AsyncSessionLocal() as db:
        if settings.SMTP_CHECKS_PAUSED or not settings.SMTP_RETRY_ENABLED:
            return []
        rows = await _fetch_due_retries(db, limit=limit)
        if not rows:
            await db.commit()
            return []

        # Move cooling routes out of the due window without spending attempts.
        # Leave other providers eligible even during a large single-provider backlog.
        ready = []
        seen = set()
        now = utc_now_naive()
        for row in rows:
            pause = budget_for(row.mx_host).pause_seconds()
            if pause:
                row.next_retry_at = now + timedelta(seconds=pause)
            elif len(ready) < limit and row.email not in seen:
                seen.add(row.email)
                ready.append(row)
        if not ready:
            await db.commit()
            return []

        entries = [
            SimpleNamespace(
                id=r.id,
                email=r.email,
                domain=r.domain,
                mx_host=r.mx_host,
                mx_records=r.mx_records,
                attempt=r.attempt,
                max_attempts=r.max_attempts,
                job_id=r.job_id,
            )
            for r in ready
        ]

        lease_until = utc_now_naive().replace(microsecond=0) + timedelta(seconds=LEASE_SECONDS)
        for entry in entries:
            entry.lease_until = lease_until
        await db.execute(
            update(SmtpRetryQueue)
            .where(SmtpRetryQueue.id.in_([e.id for e in entries]))
            .values(next_retry_at=lease_until)
        )
        await db.commit()
        return entries


async def _update_queue_entry(
    db: AsyncSession,
    queue_id: int,
    attempt: int,
    next_retry_at: Optional[datetime],
    status: str,
    last_outcome: Optional[str] = None,
    last_smtp_code: Optional[int] = None,
    last_response: Optional[str] = None,
) -> None:
    """Update a single smtp_retry_queue row."""
    values = {
        "attempt": attempt,
        "status": status,
        "updated_at": utc_now_naive(),
    }
    if next_retry_at is not None:
        values["next_retry_at"] = next_retry_at
    if last_outcome is not None:
        values["last_outcome"] = last_outcome
    if last_smtp_code is not None:
        values["last_smtp_code"] = last_smtp_code
    if last_response is not None:
        values["last_response"] = last_response

    from sqlalchemy.exc import OperationalError

    statement = update(SmtpRetryQueue).where(
        SmtpRetryQueue.id == queue_id, SmtpRetryQueue.status == "pending"
    ).values(**values)
    for retry in range(3):
        try:
            await db.execute(statement)
            await db.commit()
            return
        except OperationalError as exc:
            await db.rollback()
            if retry == 2 or not exc.orig.args or exc.orig.args[0] not in (1205, 1213):
                raise
            await asyncio.sleep(0.05 * (2 ** retry))


async def _persist_final_result(
    email: str,
    domain: str,
    smtp_result: SmtpResult,
    mx_records: List[str],
    job_id: Optional[str],
    queue_id: Optional[int] = None,
) -> None:
    """
    Upsert the final verification result to the emails table.
    Mirrors the core logic from verify_email() but for a completed retry.
    """
    # Extract signals from the SMTP result
    outcome = smtp_result.outcome
    smtp_valid = outcome == SmtpOutcome.VALID
    catch_all = smtp_result.catch_all_outcome
    if outcome == SmtpOutcome.CATCH_ALL:
        smtp_valid = None
    elif not smtp_valid and outcome != SmtpOutcome.INVALID:
        smtp_valid = catch_all = None
    probe_mismatch = smtp_result.probe_mismatch

    # These were already validated on the initial check (they're true for retries)
    syntax_valid = True
    domain_exists = True
    mx_found = True
    disposable = is_disposable(domain)
    role = is_role_based(email)

    # Phase 5: SPF/DMARC presence lookups
    spf_valid, dmarc_valid = await asyncio.gather(
        optional_record(async_get_spf_record, wire_domain(domain)),
        optional_record(async_get_dmarc_record, wire_domain(domain)),
    )

    # Score using the same logic (no smtp_ambiguous_trusted on retry —
    # retries only happen for non-trusted greylisted initially)
    username = email.split("@")[0]
    score, username_analysis = calculate_score(
        syntax_valid=syntax_valid,
        domain_exists=domain_exists,
        mx_found=mx_found,
        smtp_valid=smtp_valid,
        disposable=disposable,
        catch_all=catch_all,
        domain=domain,
        username=username,
        spf_valid=spf_valid,
        dmarc_valid=dmarc_valid,
        smtp_ambiguous_trusted=False,  # retries don't have "trusted ambiguous" concept
        smtp_outcome=outcome.value,
        role_based=role,
        probe_mismatch=probe_mismatch,
    )

    # NOTE: determine_status() does NOT accept probe_mismatch (its signature is
    # syntax_valid, domain_exists, mx_found, smtp_valid, disposable, catch_all,
    # score, domain). The probe_mismatch cap is already applied inside
    # calculate_score(), and status is derived from that score. Passing it here
    # raised TypeError on every final outcome. Same call shape as
    # services/email_service.verify_email().
    status = determine_status(
        syntax_valid=syntax_valid,
        domain_exists=domain_exists,
        mx_found=mx_found,
        smtp_valid=smtp_valid,
        disposable=disposable,
        catch_all=catch_all,
        score=score,
        domain=domain,
    )

    sub_status = determine_sub_status(
        syntax_valid=syntax_valid,
        domain_exists=domain_exists,
        mx_found=mx_found,
        smtp_valid=smtp_valid,
        disposable=disposable,
        catch_all=catch_all,
        score=score,
        domain=domain,
        smtp_outcome=outcome.value,
        role_based=role,
        probe_mismatch=probe_mismatch,
    )
    confidence = determine_confidence(
        syntax_valid=syntax_valid,
        domain_exists=domain_exists,
        mx_found=mx_found,
        smtp_valid=smtp_valid,
        disposable=disposable,
        catch_all=catch_all,
        score=score,
        domain=domain,
        smtp_outcome=outcome.value,
        role_based=role,
        probe_mismatch=probe_mismatch,
    )
    reason_code = determine_reason_code(
        syntax_valid=syntax_valid,
        domain_exists=domain_exists,
        mx_found=mx_found,
        smtp_valid=smtp_valid,
        disposable=disposable,
        catch_all=catch_all,
        score=score,
        domain=domain,
        smtp_outcome=outcome.value,
        role_based=role,
        probe_mismatch=probe_mismatch,
    )

    from schemas.schemas import EmailVerifyResponse
    response = EmailVerifyResponse(
        email=email,
        domain=domain,
        status=status,
        syntax_valid=syntax_valid,
        domain_exists=domain_exists,
        mx_found=mx_found,
        smtp_valid=smtp_valid,
        disposable=disposable,
        role_based=role,
        catch_all=catch_all,
        score=score,
        username_quality=username_analysis.get("verdict"),
        username_flags=username_analysis.get("flags"),
        verified_at=utc_now_naive(),
        mx_records=mx_records,
        dns_checked_at=utc_now_naive(),
        smtp_checked_at=utc_now_naive(),
        record_existed=True,
        dns_reused=False,
        smtp_reused=False,
        dns_check_applicable=True,
        smtp_check_applicable=True,
        smtp_outcome=outcome.value,
        smtp_response_code=smtp_result.smtp_code,
        smtp_diagnostics=smtp_result.diagnostics,
        sub_status=sub_status,
        confidence=confidence,
        reason_code=reason_code,
        spf_valid=spf_valid,
        dmarc_valid=dmarc_valid,
        probe_mismatch=probe_mismatch,
    )

    # Persist via shared upsert (same path as verify_email)
    async with AsyncSessionLocal() as session:
        # A newer foreground check may have resolved the address during backoff.
        current = (await session.execute(
            select(Email.verdict, Email.smtp_outcome, Email.smtp_diagnostics, Email.job_id).where(Email.email == email).with_for_update()
        )).first()
        if (not current or current.verdict != "unknown" or not needs_retry(current.smtp_outcome, current.smtp_diagnostics)
                or current.job_id != job_id
                or (current.smtp_diagnostics or {}).get("mx_route", mx_route(mx_records)) != mx_route(mx_records)):
            return
        if queue_id is not None:
            active = await session.scalar(select(SmtpRetryQueue.id).where(
                SmtpRetryQueue.id == queue_id, SmtpRetryQueue.status == "pending"
            ).with_for_update())
            if not active:
                return
        await async_upsert_email(session, response, current.job_id, utc_now_naive())
        if domain:
            await async_upsert_domain(session, domain, mx_records, utc_now_naive())
        await session.commit()


async def _still_unresolved(entry):
    """Recheck the lease and latest verdict after acquiring the address lock."""
    q = SmtpRetryQueue
    async with AsyncSessionLocal() as db:
        row = (await db.execute(select(q.id, q.job_id, q.attempt, q.mx_records, q.next_retry_at)
              .where(q.email == entry.email, q.status == "pending")
              .order_by(q.id).limit(1))).first()
        if not row:
            return False
        if row.id == entry.id and (row.job_id != entry.job_id or row.attempt != entry.attempt
                or row.mx_records != entry.mx_records or
                (hasattr(entry, "lease_until") and row.next_retry_at != entry.lease_until)):
            return False
        current = (await db.execute(select(Email.verdict, Email.smtp_outcome,
                Email.smtp_diagnostics, Email.job_id).where(Email.email == entry.email))).first()
        if (row.id == entry.id and current and current.verdict == "unknown"
                and current.job_id == entry.job_id
                and needs_retry(current.smtp_outcome, current.smtp_diagnostics)
                and (current.smtp_diagnostics or {}).get("mx_route", mx_route(entry.mx_records))
                    == mx_route(entry.mx_records)):
            return True
        await _update_queue_entry(db, entry.id, entry.attempt, None, "superseded")
        return False


async def _retry_one(queue_entry) -> None:
    """
    Process a single retry queue entry (a plain SimpleNamespace snapshot taken
    at claim time — NOT a live ORM object).

    Concurrency limiting is done by the caller (_run_limited) with a
    threading.BoundedSemaphore, not here.
    """
    email = queue_entry.email
    mx_host = queue_entry.mx_host
    mx_records = queue_entry.mx_records or [mx_host]
    attempt = queue_entry.attempt
    max_attempts = queue_entry.max_attempts
    job_id = queue_entry.job_id

    logger.debug("greylist_retry_start", email=email, attempt=attempt, max=max_attempts)

    # Acquire per-email lock to avoid concurrent verifications
    lock_entry = None
    try:
        if settings.RESULT_REUSE_ENABLED or settings.SMTP_RETRY_ENABLED:
            lock_entry = await email_lock_manager.acquire(email)

        # A local pause is not a failed remote attempt. Keep the queue entry pending.
        pause = budget_for(mx_host).pause_seconds()
        if settings.SMTP_CHECKS_PAUSED or pause:
            async with AsyncSessionLocal() as db:
                await _update_queue_entry(db, queue_entry.id, attempt,
                    utc_now_naive() + timedelta(seconds=max(pause, 60)), "pending")
            return

        if not await _still_unresolved(queue_entry):
            return

        # Try the stored MX host first, then fall back to the rest
        smtp_result: SmtpResult = await async_verify_smtp(
            email=email,
            mx_records=[mx_host] + [h for h in mx_records if h != mx_host],
        )

        logger.debug("greylist_retry_smtp_result", email=email,
                     outcome=smtp_result.outcome.value, code=smtp_result.smtp_code)

        if smtp_result.diagnostics.get("reason") in ("checks_paused", "provider_paused", "rate_cooldown", "local_capacity"):
            delay = max(60, smtp_result.diagnostics.get("remaining_seconds", 0))
            async with AsyncSessionLocal() as db:
                await _update_queue_entry(db, queue_entry.id, attempt,
                    utc_now_naive() + timedelta(seconds=delay), "pending")
            return

        # Determine next action based on outcome
        if needs_retry(smtp_result.outcome.value, smtp_result.diagnostics):
            if attempt < max_attempts:
                # Schedule another retry with exponential backoff
                initial_delay = settings.SMTP_RETRY_INITIAL_DELAY
                multiplier = settings.SMTP_RETRY_MULTIPLIER
                max_delay = settings.SMTP_RETRY_MAX_DELAY
                delay = max(smtp_result.diagnostics.get("remaining_seconds", 0),
                            min(initial_delay * (multiplier ** attempt), max_delay))
                next_retry_at = utc_now_naive() + timedelta(seconds=delay)
                new_attempt = attempt + 1

                async with AsyncSessionLocal() as db:
                    await _update_queue_entry(
                        db=db,
                        queue_id=queue_entry.id,
                        attempt=new_attempt,
                        next_retry_at=next_retry_at,
                        status="pending",
                        last_outcome=smtp_result.outcome.value,
                        last_smtp_code=smtp_result.smtp_code,
                        last_response=smtp_result.raw_response,
                    )
                logger.info("greylist_retry_rescheduled",
                            email=email, attempt=new_attempt, next_retry_at=next_retry_at.isoformat())
            else:
                # Max attempts exhausted — persist final 'greylisted_unconfirmed'
                async with AsyncSessionLocal() as db:
                    await _persist_final_result(
                        email=email,
                        domain=queue_entry.domain,
                        smtp_result=smtp_result,
                        mx_records=mx_records,
                        job_id=job_id, queue_id=queue_entry.id,
                    )
                    await _update_queue_entry(
                        db=db,
                        queue_id=queue_entry.id,
                        attempt=attempt,
                        next_retry_at=None,
                        status="failed",
                        last_outcome=smtp_result.outcome.value,
                        last_smtp_code=smtp_result.smtp_code,
                        last_response=smtp_result.raw_response,
                    )
                logger.info("greylist_retry_max_attempts_reached",
                            email=email, attempts=attempt)
        else:
            # Final outcome (VALID, INVALID, CATCH_ALL, TIMEOUT, BLOCKED, etc.)
            async with AsyncSessionLocal() as db:
                await _persist_final_result(
                    email=email,
                    domain=queue_entry.domain,
                    smtp_result=smtp_result,
                    mx_records=mx_records,
                    job_id=job_id, queue_id=queue_entry.id,
                )
                await _update_queue_entry(
                    db=db,
                    queue_id=queue_entry.id,
                    attempt=attempt,
                    next_retry_at=None,
                    status="completed",
                    last_outcome=smtp_result.outcome.value,
                    last_smtp_code=smtp_result.smtp_code,
                    last_response=smtp_result.raw_response,
                )
            logger.info("greylist_retry_completed",
                        email=email, outcome=smtp_result.outcome.value, attempt=attempt)

    except Exception as exc:
        logger.error("greylist_retry_failed", email=email, attempt=attempt,
                     error=str(exc), exc_info=True)
        # Unexpected error: do NOT kill the row on the first hiccup. Re-queue
        # with backoff while attempts remain; only mark 'failed' when exhausted.
        # No result is persisted to emails (we don't know what happened).
        try:
            async with AsyncSessionLocal() as db:
                if attempt < max_attempts:
                    initial_delay = settings.SMTP_RETRY_INITIAL_DELAY
                    multiplier = settings.SMTP_RETRY_MULTIPLIER
                    max_delay = settings.SMTP_RETRY_MAX_DELAY
                    delay = min(initial_delay * (multiplier ** attempt), max_delay)
                    next_retry_at = utc_now_naive() + timedelta(seconds=delay)
                    await _update_queue_entry(
                        db=db,
                        queue_id=queue_entry.id,
                        attempt=attempt + 1,
                        next_retry_at=next_retry_at,
                        status="pending",
                        last_outcome="ERROR",
                        last_response=str(exc),
                    )
                    logger.info("greylist_retry_error_requeued",
                                email=email, attempt=attempt + 1,
                                next_retry_at=next_retry_at.isoformat())
                else:
                    await _update_queue_entry(
                        db=db,
                        queue_id=queue_entry.id,
                        attempt=attempt,
                        next_retry_at=None,
                        status="failed",
                        last_outcome="ERROR",
                        last_response=str(exc),
                    )
                    logger.info("greylist_retry_error_exhausted",
                                email=email, attempts=attempt)
        except Exception as inner_exc:
            # Lease will expire on its own and the row becomes due again.
            logger.error("greylist_retry_error_state_write_failed",
                         email=email, error=str(inner_exc), exc_info=True)
    finally:
        if lock_entry is not None:
            await email_lock_manager.release(email, lock_entry)


def _run_on_thread_loop(coro):
    """Run an async coroutine on this thread's event loop (created lazily)."""
    # Each thread has its own event loop (reused via bulk_processor pattern)
    loop = getattr(threading.current_thread(), "_retry_loop", None)
    if loop is None or loop.is_closed():
        loop = asyncio.new_event_loop()
        threading.current_thread()._retry_loop = loop
    return loop.run_until_complete(coro)


def _run_limited(entry) -> None:
    """
    Executor-thread entry point: gate on the module-level threading semaphore
    (cross-thread safe), then run _retry_one on this thread's own event loop.
    """
    with _retry_sem:
        _run_on_thread_loop(_retry_one(entry))


def _make_done_callback(entry):
    """Done-callback: release in-flight slot and surface any swallowed exception."""
    def _callback(future) -> None:
        global _inflight
        with _inflight_lock:
            _inflight -= 1

        if future.cancelled():
            logger.warning("greylist_retry_future_cancelled", queue_id=entry.id, email=entry.email)
            return

        exc = future.exception()
        if exc is not None:
            logger.error(
                "greylist_retry_future_failed",
                queue_id=entry.id,
                email=entry.email,
                error=str(exc),
                exc_info=(type(exc), exc, exc.__traceback__),
            )
    return _callback


def _submit_entry(executor, entry) -> bool:
    """Submit one claimed entry; tracks in-flight count. Returns False on submit error."""
    global _inflight
    with _inflight_lock:
        _inflight += 1
    try:
        future = executor.submit(copy_context().run, _run_limited, entry)
    except Exception as exc:
        with _inflight_lock:
            _inflight -= 1
        logger.error("greylist_retry_submit_failed", queue_id=entry.id,
                     email=entry.email, error=str(exc), exc_info=True)
        return False
    future.add_done_callback(_make_done_callback(entry))
    return True


async def _poll_loop() -> None:
    """Main polling loop — runs in a background thread."""
    logger.info("greylist_retry_scheduler_started", poll_interval=POLL_INTERVAL, batch_size=BATCH_SIZE,
                max_concurrent=MAX_CONCURRENT_RETRIES, max_inflight=MAX_INFLIGHT_RETRIES,
                lease_seconds=LEASE_SECONDS)

    start_at = 0
    while not _retry_scheduler_stop.is_set():
        cycle_start = time.monotonic()
        picked = False
        full = False

        try:
            orgs = sorted(organization_ids())
            start_at %= max(1, len(orgs))
            order = orgs[start_at:] + orgs[:start_at]
            start_at += 1
            for org in order:
                with organization_scope(org):
                    with _inflight_lock:
                        inflight = _inflight
                    capacity = MAX_INFLIGHT_RETRIES - inflight

                    if capacity > 0:
                        # Claim = fetch + lease (next_retry_at += LEASE_SECONDS) + commit,
                        # all BEFORE submit, so the next cycle can't re-pick these rows.
                        claimed = await _claim_due_retries(limit=min(BATCH_SIZE, capacity))

                        if claimed:
                            picked = True
                            logger.info("greylist_retry_batch_picked", count=len(claimed), inflight=inflight)
                            executor = get_executor()
                            for entry in claimed:
                                _submit_entry(executor, entry)
                            # Don't wait — results are handled by _retry_one + done-callbacks.
                    else:
                        full = True
                        logger.debug("greylist_retry_poll_skipped_inflight_full", inflight=inflight)
        except Exception as exc:
            logger.error("greylist_retry_poll_error", error=str(exc), exc_info=True)

        # Sleep until next poll, but respect stop signal
        elapsed = time.monotonic() - cycle_start
        interval = 2 if full else POLL_INTERVAL if picked or _recovery_after else 30
        _retry_scheduler_stop.wait(max(0.1, interval - elapsed))
        for lane, until in list(_recovery_after.items()):
            if until <= time.monotonic():
                _recovery_after.pop(lane, None)

    logger.info("greylist_retry_scheduler_stopped")


def start_retry_scheduler() -> None:
    """Start the background retry scheduler thread."""
    global _retry_scheduler_thread, _retry_scheduler_stop
    if settings.SMTP_CHECKS_PAUSED or not settings.SMTP_RETRY_ENABLED:
        logger.info("greylist_retry_scheduler_disabled")
        return

    if _retry_scheduler_thread is not None and _retry_scheduler_thread.is_alive():
        logger.warning("greylist_retry_scheduler_already_running")
        return

    _retry_scheduler_stop.clear()
    _retry_scheduler_thread = threading.Thread(target=_run_scheduler_thread, name="GreylistRetryScheduler", daemon=True)
    _retry_scheduler_thread.start()
    logger.info("greylist_retry_scheduler_thread_started")


def stop_retry_scheduler(wait: bool = True) -> None:
    """Stop the background retry scheduler thread."""
    global _retry_scheduler_thread, _retry_scheduler_stop
    _retry_scheduler_stop.set()
    if _retry_scheduler_thread is not None:
        _retry_scheduler_thread.join(timeout=5 if wait else 0)
        _retry_scheduler_thread = None
    logger.info("greylist_retry_scheduler_stopped")


def _run_scheduler_thread() -> None:
    """Thread entry point — creates event loop and runs _poll_loop."""
    loop = asyncio.new_event_loop()
    threading.current_thread()._retry_loop = loop
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(_poll_loop())
    finally:
        loop.close()