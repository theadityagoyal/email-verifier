import asyncio
from datetime import datetime, timedelta
from typing import Optional, List

from sqlalchemy import or_, select
from models.operations import Suppression
from services.job_activity import set_stage
from services import bulk_dns

from validators.syntax_validator import validate_syntax, is_role_based, wire_domain
from validators.dns_validator import optional_record, LookupUnavailable, async_check_domain_exists, async_get_mx_records, async_get_spf_record, async_get_dmarc_record
from validators.smtp_providers import SMTP_EVIDENCE_VERSION, mx_route
from validators.smtp_policy import needs_retry
from validators.smtp_attempts import before_recipient, transport_record
from validators.smtp_validator import async_verify_smtp, SmtpResult, SmtpOutcome
from validators.disposable_checker import is_disposable
from validators.score_calculator import calculate_score, determine_status, determine_sub_status, determine_confidence, determine_reason_code, TRUSTED_DOMAINS
from schemas.schemas import EmailVerifyResponse
from models.database import verification_session
from models.models import Email as EmailModel, Domain as DomainModel, SmtpRetryQueue, EmailStatus, DeliveryFeedback
from services.job_checkpoint import _update_job_counter
from services.domain_service import async_upsert_email, async_upsert_domain, async_upsert_email_error_terminal
from utils.config import settings
from utils.logging import get_logger
from utils.timezone import utc_now_naive
from utils.verification_lock import email_lock_manager, share_verification

from services.assessment import assess
from services.delivery_history import enrich_rows, provider_for

logger = get_logger(__name__)


def _is_fresh(checked_at: Optional[datetime], ttl_days: int, now: datetime) -> bool:
    """
    Pure helper — is a previously-recorded check still inside its TTL window?
    Kept side-effect-free and separate so it's trivially unit-testable
    (see tests/test_verification_reuse.py) without needing DB/DNS/SMTP mocks.
    """
    if not checked_at:
        return False
    return (now - checked_at) < timedelta(days=ttl_days)


async def _fetch_existing_email(email: str, domain: str):
    """Short-lived read of the current DB row for this email, if any."""
    try:
        async with asyncio.timeout(settings.DB_CONNECT_TIMEOUT + 5), verification_session() as session:
            result = await session.execute(
                select(EmailModel, DomainModel.mx_records)
                .outerjoin(DomainModel, DomainModel.domain == domain)
                .where(EmailModel.email == email)
            )
            row = result.first()
            return (row[0], row[1] or []) if row else (None, [])
    except Exception as exc:
        logger.error("fetch_existing_email_failed", email=email, error=str(exc), exc_info=True)
        return None, []


class PersistenceError(RuntimeError):
    pass


async def _needs_delivery_context(session, response):
    """Manual suppression is independent of the delivery history window."""
    targets = [response.email]
    if response.domain:
        targets.append(response.domain)
    return await session.scalar(select(or_(
        select(DeliveryFeedback.id).where(
            DeliveryFeedback.recorded_at >= utc_now_naive() - timedelta(days=30)
        ).exists(),
        select(Suppression.id).where(Suppression.target.in_(targets)).exists(),
    )))


async def _persist_result(response, job_id, now):
    """Retry only storage, never the SMTP probe. Each attempt uses a new session."""
    response.assessment = assess(response)
    from sqlalchemy.exc import DBAPIError, TimeoutError as PoolTimeout
    for attempt in range(3):
        try:
            async with asyncio.timeout(settings.DB_CONNECT_TIMEOUT + 15), verification_session() as session:
                if response.status == EmailStatus.error:
                    await async_upsert_email_error_terminal(
                        session,
                        email=response.email,
                        domain=response.domain,
                        syntax_valid=response.syntax_valid,
                        job_id=job_id,
                        verification_error=response.verification_error,
                        now=now,
                    )
                else:
                    await async_upsert_email(session, response, job_id, now)
                    if not response.smtp_reused:
                        await _schedule_smtp_retry(session, response, job_id, now)
                # Check the indexed workspace feedback window before locking the
                # domain counter. Most new workspaces have no reports to aggregate.
                if job_id:
                    needs_stored_mx = (response.mx_found and not response.smtp_diagnostics
                                       and (response.dns_reused or not response.mx_records))
                    needs_history = (response.status == EmailStatus.error or needs_stored_mx
                                     or await _needs_delivery_context(session, response))
                if response.domain:
                    await async_upsert_domain(session, response.domain, None if response.dns_reused else response.mx_records, now)
                if job_id:
                    if needs_history:
                        saved = await session.scalar(select(EmailModel).where(EmailModel.email == response.email))
                        if saved:
                            await enrich_rows(session, [saved], [response])
                    else:
                        response.mail_provider, response.provider_source = provider_for(
                            response.smtp_diagnostics, response.mx_records if response.mx_found else None)
                        response.delivery_history = None
                    await session.run_sync(_update_job_counter, job_id, response)
                await session.commit()
                return
        except Exception as exc:
            logger.warning("verification_persist_failed", job_id=job_id,
                           attempt=attempt + 1, error_type=type(exc).__name__)
            if attempt < 2 and isinstance(exc, (DBAPIError, PoolTimeout, TimeoutError)):
                await asyncio.sleep(0.25 * 4 ** attempt)
                continue
            raise PersistenceError("Verification result was not committed") from exc


def _first_retry_delay(diagnostics):
    remaining = (diagnostics or {}).get("remaining_seconds", 0)
    # A queued address never contacted the server. Let the scheduler's
    # recovery lane admit it once the shared pause expires.
    if (diagnostics or {}).get("reason") == "local_capacity":
        return max(1, remaining)
    if remaining > 0 and diagnostics.get("reason") in ("rate_cooldown", "provider_paused"):
        return remaining
    return max(remaining, min(settings.SMTP_RETRY_INITIAL_DELAY, settings.SMTP_RETRY_MAX_DELAY))


async def _schedule_smtp_retry(session, response, job_id, now):
    """Update the queue atomically with the latest result, scoped to this workspace."""
    # The email upsert already serializes writers for this address. Avoid
    # taking InnoDB gap locks on unrelated pending retries during bulk uploads.
    ids = (await session.scalars(select(SmtpRetryQueue.id).where(
        SmtpRetryQueue.email == response.email, SmtpRetryQueue.status == "pending"
    ))).all()
    pending = (await session.scalars(select(SmtpRetryQueue).where(
        SmtpRetryQueue.id.in_(ids), SmtpRetryQueue.status == "pending"
    ).order_by(SmtpRetryQueue.id).with_for_update())).all() if ids else []
    retryable = response.result == "unknown" and needs_retry(response.smtp_outcome, response.smtp_diagnostics)
    transport = before_recipient(response.smtp_diagnostics)
    routes = response.mx_records or []
    dns_pending = response.reason_code == "DNS_UNAVAILABLE" and not response.disposable
    if (not settings.SMTP_RETRY_ENABLED or not retryable or (not routes and not dns_pending)
            or settings.SMTP_RETRY_MAX_ATTEMPTS < 1):
        for entry in pending:
            entry.status = "completed"
        return
    if pending and (pending[0].job_id != job_id or pending[0].mx_records != routes):
        # Retire an obsolete route so its leased worker cannot close the new retry.
        for entry in pending:
            entry.status = "superseded"
        pending = []
    deferred = transport or (response.smtp_diagnostics or {}).get("stage") == "queue"
    host = routes[0] if routes else ""
    if pending:
        # A manual check must not restart the backoff or create parallel retries.
        if not deferred:
            pending[0].last_outcome = response.smtp_outcome
            pending[0].attempt = max(1, pending[0].attempt)
        pending[0].job_id = job_id
        pending[0].mx_host = host
        pending[0].mx_records = routes
        for duplicate in pending[1:]:
            duplicate.status = "superseded"
        return
    delay = _first_retry_delay(response.smtp_diagnostics)
    session.add(SmtpRetryQueue(
        email=response.email, domain=response.domain, mx_host=host,
        last_response=transport_record(response.smtp_diagnostics, 1) if transport else None,
        last_smtp_code=response.smtp_response_code if transport else None,
        mx_records=routes, attempt=0 if deferred else 1, max_attempts=settings.SMTP_RETRY_MAX_ATTEMPTS,
        next_retry_at=now + timedelta(seconds=delay), last_outcome=response.smtp_outcome,
        job_id=job_id, status="pending",
    ))


async def _lookup_dns(domain):
    checked_at = utc_now_naive()
    exists = None
    try:
        exists = await async_check_domain_exists(domain)
        records = tuple(await async_get_mx_records(domain)) if exists else ()
    except (LookupUnavailable, TimeoutError):
        return bulk_dns.DnsRecords(exists, None, None, None, checked_at)
    spf = dmarc = None
    if exists:
        spf, dmarc = await asyncio.gather(
            optional_record(async_get_spf_record, domain),
            optional_record(async_get_dmarc_record, domain),
        )
    return bulk_dns.DnsRecords(exists, records, spf, dmarc, checked_at)


@share_verification
async def verify_email(email: str, job_id: Optional[str] = None, force_fresh: bool = False) -> EmailVerifyResponse:
    """
    Full async email verification pipeline with smart result reuse:
      syntax → [lock] → existing-record lookup → domain DNS/MX (reused or
      fresh) → SMTP/catch-all (reused or fresh) → disposable/role checks →
      score → persist → [unlock]

    Syntax and disposable checks are pure/cheap (no I/O) and are ALWAYS
    recomputed. DNS+MX and SMTP+catch-all are reused from the existing DB
    record when a fresh-enough previous check exists (see
    utils/config.py: RESULT_REUSE_ENABLED, DNS_MX_TTL_DAYS, SMTP_TTL_DAYS).

    Args:
        email: The email address to verify
        job_id: Optional bulk job this verification belongs to (stamped onto
            the persisted Email row, same as before)
        force_fresh: If True, bypass TTL cache and force fresh DNS/SMTP checks

    Returns:
        EmailVerifyResponse: Verification results, including reuse metadata
        (record_existed, dns_reused, smtp_reused, dns_check_applicable,
        smtp_check_applicable) used by callers for job-level metrics.
    """
    logger.info("verify_start", email=email, force_fresh=force_fresh)

    # Track whether syntax validation succeeded, for error response
    syntactic_valid: Optional[bool] = None

    try:
        # 1. Syntax validation (always fresh, no I/O, no lock needed)
        set_stage("Checking syntax")
        syntactic_valid, normalized, domain = validate_syntax(email)
        logger.info("syntax_checked", email=email, syntax_valid=syntactic_valid, domain=domain)
        if not syntactic_valid:
            response = _build_invalid_response(email=email, syntax_valid=False)
            set_stage("Saving result")
            await _persist_result(response, job_id, utc_now_naive())
            return response

        email = normalized  # use normalised form from here on
        reuse_enabled = settings.RESULT_REUSE_ENABLED and not force_fresh

        lock_entry = None
        if reuse_enabled or settings.SMTP_RETRY_ENABLED:
            set_stage("Waiting for address lock")
            lock_entry = await email_lock_manager.acquire(email)

        try:
            now = utc_now_naive()

            # 2. Role-based check (cheap, no I/O, always fresh)
            role = is_role_based(email)
            logger.info("role_checked", email=email, role=role)

            # 3. Disposable check (no I/O, always fresh)
            # FIX: Run in thread to avoid blocking the event loop
            set_stage("Checking domain type")
            disposable = await asyncio.to_thread(is_disposable, domain)
            logger.info("disposable_checked", email=email, disposable=disposable)

            # 4. Look up any existing record for reuse decisions
            existing: Optional[EmailModel] = None
            cached_mx = []
            if reuse_enabled:
                set_stage("Checking saved results")
                existing, cached_mx = await _fetch_existing_email(email, domain)

            record_existed = existing is not None
            is_trusted = domain.lower() in TRUSTED_DOMAINS

            dns_mx_ttl_days = settings.DNS_MX_TTL_DAYS
            smtp_ttl_days = settings.SMTP_TTL_DAYS

            dns_fresh = (
                reuse_enabled and existing is not None
                and existing.domain_exists is not None and existing.mx_found is not None
                and bool(existing.mx_found) == bool(cached_mx)
                and _is_fresh(existing.dns_checked_at, dns_mx_ttl_days, now)
            )
            smtp_fresh = (
                reuse_enabled and existing is not None
                and (existing.smtp_diagnostics or {}).get("version") == SMTP_EVIDENCE_VERSION
                and existing.smtp_outcome in ("valid", "invalid", "catch_all")
                and _is_fresh(existing.smtp_checked_at, smtp_ttl_days, now)
            )

            # dns_check_applicable: would we EVER need a real DNS lookup for
            # this email (i.e. it's not on the trusted fast path, which
            # never touches DNS regardless of reuse settings)?
            dns_check_applicable = True
            dns_reused = False
            dns_checked_at = existing.dns_checked_at if existing else None

            if dns_fresh:
                domain_exists = bool(existing.domain_exists)
                mx_found = bool(existing.mx_found)
                mx_records_for_smtp = cached_mx if mx_found else []
                dns_reused = True
                logger.info("dns_reused", email=email, domain=domain,
                            checked_at=str(existing.dns_checked_at))
                # dns_checked_at intentionally left as the existing value —
                # we did not recheck, so its "freshness clock" must not reset.
                # DNS was fresh (reused) - SPF/DMARC not checked in this run, use existing or None
                spf_valid = bool(existing.spf_valid) if existing and existing.spf_valid is not None else None
                dmarc_valid = bool(existing.dmarc_valid) if existing and existing.dmarc_valid is not None else None
            else:
                set_stage("Checking DNS and mail records")
                dns_name = wire_domain(domain)
                if job_id and settings.RESULT_REUSE_ENABLED and dns_mx_ttl_days > 0:
                    records, dns_reused = await bulk_dns.lookup(job_id, dns_name, _lookup_dns, fresh=force_fresh)
                else:
                    records = await _lookup_dns(dns_name)
                domain_exists = records.exists
                if records.mx is None:
                    response = EmailVerifyResponse(
                        email=email, domain=domain, syntax_valid=True, domain_exists=domain_exists,
                        status=EmailStatus.uncertain, score=None, role_based=role, disposable=disposable,
                        verified_at=now, record_existed=record_existed, smtp_check_applicable=False,
                        smtp_outcome="unknown", smtp_diagnostics={"stage": "mx", "reason": "mx_resolution_failed"},
                        sub_status="dns_unavailable", reason_code="DNS_UNAVAILABLE", confidence="low")
                    await _persist_result(response, job_id, now)
                    return response
                mx_records_for_smtp = list(records.mx)
                mx_found = bool(mx_records_for_smtp)
                dns_checked_at = records.checked_at
                spf_valid, dmarc_valid = records.spf, records.dmarc
                logger.info("mx_checked", email=email, mx_records=mx_records_for_smtp, mx_found=mx_found)

            # 6. SMTP verification
            smtp_check_applicable = (not disposable) and mx_found
            smtp_reused = False
            smtp_checked_at = existing.smtp_checked_at if existing else None
            smtp_outcome: Optional[str] = None
            smtp_diagnostics = None
            smtp_response_code: Optional[int] = None
            smtp_ambiguous_trusted = False  # Phase 3: true if trusted domain + ambiguous SMTP outcome
            probe_mismatch = False  # BUGFIX: default so it's always defined, even when
                                     # smtp_check_applicable=False or smtp_fresh=True

            if not smtp_check_applicable:
                smtp_valid = False
                catch_all = False
                # Not applicable (disposable / no MX) — leave
                # smtp_checked_at untouched.
            elif smtp_fresh and existing.smtp_diagnostics.get("mx_route") == mx_route(mx_records_for_smtp):
                smtp_valid = bool(existing.smtp_valid)
                catch_all = bool(existing.catch_all)
                smtp_outcome = existing.smtp_outcome
                smtp_diagnostics = existing.smtp_diagnostics
                smtp_response_code = existing.smtp_response_code
                # cached row pe probe_mismatch column nahi hai, sub_status se nikalo
                probe_mismatch = (existing.sub_status == "mailbox_accepted_unverified")
                smtp_reused = True
                # BUGFIX: Recompute smtp_ambiguous_trusted from reused smtp_outcome
                # so scoring matches the fresh-check branch for trusted domains
                ambiguous_outcomes = {SmtpOutcome.TIMEOUT, SmtpOutcome.GREYLISTED, SmtpOutcome.TEMP_FAILURE, SmtpOutcome.BLOCKED, SmtpOutcome.UNKNOWN}
                if is_trusted and smtp_outcome in {o.value for o in ambiguous_outcomes}:
                    smtp_ambiguous_trusted = True
                    smtp_valid = None
                logger.info("smtp_reused", email=email, checked_at=str(existing.smtp_checked_at))
            else:
                set_stage("Checking mailbox (SMTP)")
                smtp_result: SmtpResult = await async_verify_smtp(email, mx_records_for_smtp)

                smtp_outcome = smtp_result.outcome.value
                smtp_diagnostics = smtp_result.diagnostics
                smtp_response_code = smtp_result.smtp_code
                probe_mismatch = smtp_result.probe_mismatch
                smtp_checked_at = None if smtp_diagnostics.get("stage") == "queue" or before_recipient(smtp_diagnostics) else now

                # Phase 3: Handle ambiguous outcomes for trusted domains
                # (TIMEOUT, GREYLISTED, TEMP_FAILURE, BLOCKED) — treat as "ambiguous" not "invalid"
                ambiguous_outcomes = {SmtpOutcome.TIMEOUT, SmtpOutcome.GREYLISTED, SmtpOutcome.TEMP_FAILURE, SmtpOutcome.BLOCKED, SmtpOutcome.UNKNOWN}

                if is_trusted and smtp_result.outcome in ambiguous_outcomes:
                    # Ambiguous result for trusted domain — don't penalize, treat as couldn't verify
                    smtp_valid = None
                    catch_all = False
                    smtp_ambiguous_trusted = True
                    logger.info("smtp_ambiguous_trusted", email=email, outcome=smtp_outcome, code=smtp_response_code)
                else:
                    smtp_valid = smtp_result.outcome == SmtpOutcome.VALID
                    catch_all = smtp_result.catch_all_outcome

                logger.info("smtp_checked", email=email, smtp_valid=smtp_valid, catch_all=catch_all,
                            smtp_outcome=smtp_outcome, smtp_code=smtp_response_code, ambiguous=smtp_ambiguous_trusted, probe_mismatch=probe_mismatch)

            if smtp_outcome not in (None, "valid", "invalid"):
                smtp_valid = None
                catch_all = True if smtp_outcome == "catch_all" else None

            # 7. Score & status determination
            username = email.split("@")[0]
            score, username_analysis = calculate_score(
                syntax_valid=syntactic_valid,
                domain_exists=domain_exists,
                mx_found=mx_found,
                smtp_valid=smtp_valid,
                disposable=disposable,
                catch_all=catch_all,
                domain=domain or "",
                username=username,
                smtp_ambiguous_trusted=smtp_ambiguous_trusted,
                spf_valid=spf_valid,
                dmarc_valid=dmarc_valid,
                smtp_outcome=smtp_outcome,
                role_based=role,
                probe_mismatch=probe_mismatch,
            )

            status = determine_status(
                syntax_valid=syntactic_valid,
                domain_exists=domain_exists,
                mx_found=mx_found,
                smtp_valid=smtp_valid,
                disposable=disposable,
                catch_all=catch_all,
                score=score,
                domain=domain or "",
            )

            # Phase 2: Sub-status, confidence, reason code
            sub_status = determine_sub_status(
                syntax_valid=syntactic_valid,
                domain_exists=domain_exists,
                mx_found=mx_found,
                smtp_valid=smtp_valid,
                disposable=disposable,
                catch_all=catch_all,
                score=score,
                domain=domain or "",
                smtp_outcome=smtp_outcome,
                role_based=role,
                probe_mismatch=probe_mismatch,
            )
            confidence = determine_confidence(
                syntax_valid=syntactic_valid,
                domain_exists=domain_exists,
                mx_found=mx_found,
                smtp_valid=smtp_valid,
                disposable=disposable,
                catch_all=catch_all,
                score=score,
                domain=domain or "",
                smtp_outcome=smtp_outcome,
                role_based=role,
                probe_mismatch=probe_mismatch,
            )
            reason_code = determine_reason_code(
                syntax_valid=syntactic_valid,
                domain_exists=domain_exists,
                mx_found=mx_found,
                smtp_valid=smtp_valid,
                disposable=disposable,
                catch_all=catch_all,
                score=score,
                domain=domain or "",
                smtp_outcome=smtp_outcome,
                role_based=role,
                probe_mismatch=probe_mismatch,
            )

            logger.info("verify_done", email=email, status=status, score=score,
                        dns_reused=dns_reused, smtp_reused=smtp_reused, record_existed=record_existed,
                        sub_status=sub_status, confidence=confidence, reason_code=reason_code)

            response = _build_response(
                email=email,
                domain=domain,
                syntax_valid=syntactic_valid,
                domain_exists=domain_exists,
                mx_found=mx_found,
                smtp_valid=smtp_valid,
                disposable=disposable,
                role_based=role,
                catch_all=catch_all,
                score=score,
                status=status,
                username_quality=username_analysis.get("verdict"),
                username_flags=username_analysis.get("flags"),
                mx_records=mx_records_for_smtp,
                dns_checked_at=dns_checked_at,
                smtp_checked_at=smtp_checked_at,
                record_existed=record_existed,
                dns_reused=dns_reused,
                smtp_reused=smtp_reused,
                dns_check_applicable=dns_check_applicable,
                smtp_check_applicable=smtp_check_applicable,
                smtp_outcome=smtp_outcome,
                smtp_response_code=smtp_response_code,
                smtp_diagnostics=smtp_diagnostics,
                sub_status=sub_status,
                confidence=confidence,
                reason_code=reason_code,
                spf_valid=spf_valid,
                dmarc_valid=dmarc_valid,
                probe_mismatch=probe_mismatch,
            )

            # Persist BEFORE releasing the lock — this is what actually
            # prevents a duplicate concurrent verification: the next
            # waiter (blocked on email_lock_manager.acquire below) won't
            # see this row as "existing" until it's actually committed.
            set_stage("Saving result")
            await _persist_result(response, job_id, now)
            response.mail_provider, response.provider_source = provider_for(smtp_diagnostics, response.mx_records)
            if not job_id:
                # History is advisory. A failed report read must never invalidate a check.
                try:
                    async with verification_session() as session:
                        saved = await session.scalar(select(EmailModel).where(EmailModel.email == email))
                        if saved:
                            await enrich_rows(session, [saved], [response])
                except Exception as exc:
                    logger.warning("delivery_history_unavailable", error_type=type(exc).__name__)
            return response

        finally:
            if lock_entry is not None:
                await email_lock_manager.release(email, lock_entry)

    except PersistenceError:
        raise
    except Exception as e:
        logger.error(f"Email verification failed for {email}: {str(e)}", exc_info=True)
        # Return a safe fallback response indicating verification error
        # Pass syntactic_valid if it was computed before the exception
        # Use a concise, user-safe error summary (no stack traces)
        error_summary = f"Verification error: {type(e).__name__}"
        response = _build_error_response(
            email=email,
            syntax_valid=syntactic_valid,
            error_msg=error_summary,
        )
        set_stage("Saving result")
        await _persist_result(response, job_id, utc_now_naive())
        return response


def _build_response(
    email: str,
    domain: str | None,
    syntax_valid: bool = False,
    domain_exists: bool = False,
    mx_found: bool = False,
    smtp_valid: bool | None = False,
    disposable: bool = False,
    role_based: bool = False,
    catch_all: bool | None = False,
    score: int | None = 0,
    status=None,
    username_quality: str | None = None,
    username_flags: Optional[List[str]] = None,
    mx_records: Optional[List[str]] = None,
    dns_checked_at: Optional[datetime] = None,
    smtp_checked_at: Optional[datetime] = None,
    record_existed: bool = False,
    dns_reused: bool = False,
    smtp_reused: bool = False,
    dns_check_applicable: bool = True,
    smtp_check_applicable: bool = True,
    smtp_outcome: str | None = None,
    smtp_response_code: int | None = None,
    smtp_diagnostics: dict | None = None,
    sub_status: str | None = None,
    confidence: str | None = None,
    reason_code: str | None = None,
    spf_valid: bool | None = None,
    dmarc_valid: bool | None = None,
    probe_mismatch: bool | None = None,
) -> EmailVerifyResponse:
    """Build the EmailVerifyResponse object."""
    return EmailVerifyResponse(
        email=email,
        domain=domain,
        syntax_valid=syntax_valid,
        domain_exists=domain_exists,
        mx_found=mx_found,
        smtp_valid=smtp_valid,
        disposable=disposable,
        role_based=role_based,
        catch_all=catch_all,
        score=score,
        status=status,
        username_quality=username_quality,
        username_flags=username_flags,
        mx_records=mx_records,
        dns_checked_at=dns_checked_at,
        smtp_checked_at=smtp_checked_at,
        record_existed=record_existed,
        dns_reused=dns_reused,
        smtp_reused=smtp_reused,
        dns_check_applicable=dns_check_applicable,
        smtp_check_applicable=smtp_check_applicable,
        smtp_outcome=smtp_outcome,
        smtp_response_code=smtp_response_code,
        smtp_diagnostics=smtp_diagnostics,
        sub_status=sub_status,
        confidence=confidence,
        reason_code=reason_code,
        spf_valid=spf_valid,
        dmarc_valid=dmarc_valid,
        probe_mismatch=probe_mismatch,
        verified_at=utc_now_naive(),
    )


def _build_invalid_response(email: str, syntax_valid: bool) -> EmailVerifyResponse:
    """Build a response for syntax-invalid emails."""
    return EmailVerifyResponse(
        email=email,
        domain=None,
        syntax_valid=syntax_valid,
        domain_exists=False,
        mx_found=False,
        smtp_valid=False,
        disposable=False,
        role_based=False,
        catch_all=False,
        score=0,
        status=EmailStatus.invalid,
        username_quality=None,
        username_flags=None,
        mx_records=None,
        dns_checked_at=None,
        smtp_checked_at=None,
        record_existed=False,
        dns_reused=False,
        smtp_reused=False,
        dns_check_applicable=False,
        smtp_check_applicable=False,
        smtp_outcome=None,
        smtp_response_code=None,
        sub_status=None,
        confidence=None,
        reason_code="SYNTAX_INVALID" if not syntax_valid else None,
        spf_valid=None,
        dmarc_valid=None,
        probe_mismatch=None,
        verified_at=utc_now_naive(),
    )


def _build_error_response(email: str, syntax_valid: bool | None, error_msg: str) -> EmailVerifyResponse:
    """Build a response for verification errors."""
    return EmailVerifyResponse(
        email=email,
        domain=None,
        syntax_valid=syntax_valid,
        domain_exists=None,
        mx_found=None,
        smtp_valid=None,
        disposable=None,
        role_based=None,
        catch_all=None,
        score=None,
        status=EmailStatus.error,
        username_quality=None,
        username_flags=None,
        mx_records=None,
        dns_checked_at=None,
        smtp_checked_at=None,
        record_existed=False,
        dns_reused=False,
        smtp_reused=False,
        dns_check_applicable=False,
        smtp_check_applicable=False,
        smtp_outcome=None,
        smtp_response_code=None,
        sub_status=None,
        confidence=None,
        reason_code=None,
        spf_valid=None,
        dmarc_valid=None,
        probe_mismatch=None,
        verification_error=error_msg,
        verified_at=utc_now_naive(),
    )
