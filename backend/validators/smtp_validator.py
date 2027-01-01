import smtplib
import socket
import threading
from collections import OrderedDict
from weakref import WeakValueDictionary
from ipaddress import ip_address
import errno
from contextlib import contextmanager
from validators.syntax_validator import wire_domain
import asyncio
import secrets
import string
from typing import List, Optional
import time
from time import monotonic
from dataclasses import dataclass, field, replace
from validators.smtp_providers import (
    GATEWAYS, SMTP_EVIDENCE_VERSION, SmtpOutcome, detect_provider, enhanced_code,
    mx_route, recipient_failure, recipient_limit, transport_failure,
)
from utils.config import settings
from validators.smtp_policy import budget_for
from utils.logging import get_logger

logger = get_logger(__name__)

# ── Settings ──
SENDER_EMAIL = settings.SMTP_SENDER_EMAIL
HELO_DOMAIN = settings.SMTP_HELO_DOMAIN
SMTP_TIMEOUT = settings.SMTP_TIMEOUT
SMTP_RETRIES = settings.SMTP_RETRIES
SMTP_MAX_MX_TO_TRY = settings.SMTP_MAX_MX_TO_TRY

# Domain behaviour can change before an individual mailbox result expires.
# Store only the responding MX and the outcome of an unambiguous control pair.
_CONTROL_TTL_SECONDS = 3600
_CONTROL_CACHE_LIMIT = 4096
_controls = OrderedDict()
_control_locks = WeakValueDictionary()
_control_guard = threading.Lock()


@dataclass(frozen=True)
class SmtpResult:
    """
    Structured result of an SMTP check.

    Fields:
        outcome: Classified SmtpOutcome enum
        smtp_code: Raw 3-digit SMTP reply code (0 if no code available)
        raw_response: Redacted reply summary for the retry queue
        catch_all_outcome: Random probe also accepted (True only for CATCH_ALL)
        probe_mismatch: The two controls gave conflicting mailbox signals.
    """
    outcome: SmtpOutcome
    smtp_code: int
    raw_response: str
    catch_all_outcome: bool
    probe_mismatch: bool
    diagnostics: dict = field(default_factory=dict)


def _random_email(domain: str) -> str:
    """Generate a random email address for the given domain to test catch-all."""
    chars = string.ascii_lowercase + string.digits
    local = "".join(secrets.choice(chars) for _ in range(20))
    return f"{local}@{domain}"


# Common first-name-like tokens for realistic fake probes.
# These are short, human-like patterns (not real names, just "looks human-typed").
_REALISTIC_PREFIXES = (
    "ajohnson", "bsmith", "cwilliams", "djones", "ebrown", "fdavis", "gwilson",
    "hlee", "iwhite", "jharris", "kmartin", "lthomas", "mgarcia", "nmartinez",
    "orobinson", "pclark", "qrodriguez", "rlewis", "slee", "swalker", "thall",
    "uyoung", "vallen", "wking", "xwright", "ylop", "zscott", "maria", "jose",
    "david", "james", "michael", "robert", "william", "richard", "charles",
    "joseph", "thomas", "christopher", "daniel", "matthew", "anthony", "mark",
    "donald", "steven", "paul", "andrew", "joshua", "kenneth", "kevin", "brian",
    "george", "edward", "ronald", "timothy", "jason", "jeffrey", "ryan", "jacob",
    "gary", "nicholas", "eric", "jonathan", "stephen", "larry", "justin", "scott",
    "brandon", "benjamin", "samuel", "gregory", "frank", "alexander", "raymond",
    "patrick", "jack", "dennis", "jerry", "tyler", "aaron", "jose", "adam",
    "nathan", "henry", "zachary", "douglas", "peter", "kyle", "walter", "arthur",
    "dylan", "ryan", "christian", "jordan", "ethan", "austin", "sean", "alex",
    "ashley", "amanda", "jennifer", "lisa", "sarah", "karen", "michelle", "kimberly",
    "emily", "heather", "nicole", "jessica", "elizabeth", "laura", "stephanie",
    "rebecca", "sharon", "cynthia", "kathleen", "amy", "angela", "melissa",
    "deborah", "dorothy", "lisa", "nancy", "helen", "sandra", "donna", "carol",
    "ruth", "sharon", "lisa", "michelle", "laura", "sarah", "kimberly", "emily",
    "amanda", "melissa", "deborah", "dorothy", "lisa", "nancy", "karen", "betty",
    "helen", "sandra", "donna", "carol", "ruth", "sharon", "michelle", "laura",
    "sarah", "amber", "brittany", "courtney", "heather", "jennifer", "jessica",
    "laura", "lindsey", "megan", "nicole", "rachel", "sarah", "stephanie",
    "tiffany", "victoria", "ashley", "brittany", "emily", "heather", "jennifer",
    "jessica", "laura", "lisa", "mary", "nicole", "sarah", "stephanie"
)


def _realistic_fake_email(domain: str) -> str:
    """Keep a name prefix but avoid colliding with common name+number accounts."""
    return f"{secrets.choice(_REALISTIC_PREFIXES)}{secrets.token_hex(8)}@{domain}"


def _recipient_missing(code: int | None, text: str, provider: str = "Other") -> bool:
    return code is not None and recipient_failure(provider, code, text) == SmtpOutcome.INVALID


def _classify_outcome(
    target_code: int,
    target_text: str,
    obvious_code: int | None,
    obvious_text: str,
    realistic_code: int | None,
    realistic_text: str,
    provider: str = "Other",
) -> SmtpResult:
    """
    Classify raw SMTP response codes into SmtpOutcome using dual-probe logic.

    Args:
        target_code: SMTP code for the target email RCPT
        target_text: SMTP response text for target email
        obvious_code: SMTP code for obvious-fake (random) probe RCPT
        obvious_text: SMTP response text for obvious-fake probe
        realistic_code: SMTP code for realistic-fake probe RCPT
        realistic_text: SMTP response text for realistic-fake probe

    Returns:
        SmtpResult with outcome, code, raw_response, catch_all flag, probe_mismatch flag
    """
    if recipient_limit(target_code, target_text) or (
        target_code == 250 and (
            recipient_limit(obvious_code, obvious_text) or
            recipient_limit(realistic_code, realistic_text)
        )
    ):
        # Keep the original RCPT code. The limit may be on a later control.
        return SmtpResult(SmtpOutcome.RECIPIENT_LIMIT, target_code, "", False, False)
    if target_code == 250 and provider in GATEWAYS:
        return SmtpResult(SmtpOutcome.GATEWAY_ACCEPTED, 250, "", False, False)
    if target_code == 250:
        details = (f"{target_text} | obvious {obvious_code}: {obvious_text}"
                   f" | realistic {realistic_code}: {realistic_text}")
        if obvious_code == realistic_code == 250:
            return SmtpResult(SmtpOutcome.CATCH_ALL, 250, details, True, False)
        missing_a = _recipient_missing(obvious_code, obvious_text, provider)
        missing_b = _recipient_missing(realistic_code, realistic_text, provider)
        if missing_a and missing_b:
            return SmtpResult(SmtpOutcome.VALID, 250, details, False, False)
        if (missing_a and realistic_code == 250) or (missing_b and obvious_code == 250):
            return SmtpResult(SmtpOutcome.EVASION_SUSPECTED, 250, details, False, True)
        return SmtpResult(SmtpOutcome.UNKNOWN, 250, details, False, False)

    outcome = recipient_failure(provider, target_code, target_text)
    return SmtpResult(outcome, target_code, target_text, False, False)


def _policy_detail(text):
    # Allowlisted categories only. Never persist raw provider text or URLs.
    msg = text.casefold()
    if "spamhaus" in msg:
        return "spamhaus"
    if any(k in msg for k in ("blocklist", "blacklist", "ip reputation", "ip listed", "ip address blocked")):
        return "ip_reputation"
    if "spf" in msg or "dmarc" in msg or "authentication" in msg:
        return "sender_auth"
    if "helo" in msg or "reverse dns" in msg or "ptr record" in msg:
        return "server_identity"
    return "policy"


def _public_mx(mx_host):
    # Pin the numeric address after checking it. Do not resolve the name a second time.
    addresses = []
    for info in socket.getaddrinfo(mx_host, 25, type=socket.SOCK_STREAM):
        address = ip_address(info[4][0])
        if address.is_global and not address.is_multicast and not address.is_reserved:
            addresses.append(str(address))
    return list(dict.fromkeys(addresses))


def _smtp_check(email: str, mx_host: str, timeout: int) -> SmtpResult:
    started = monotonic()
    provider = detect_provider(mx_host)
    # Only numeric codes and known stage names leave the SMTP session.
    trace = {"provider": provider, "replies": [], "version": SMTP_EVIDENCE_VERSION,
             "gateway": provider in GATEWAYS}

    def record(stage, code, text):
        reply = {"stage": stage, "code": code, "enhanced": enhanced_code(text)}
        if stage in ("target", "control_a", "control_b") and code != 250:
            reply["signal"] = recipient_failure(provider, code, text).value
        if reply.get("signal") == "blocked" or (
            stage not in ("target", "control_a", "control_b")
            and transport_failure(provider, code, text) == SmtpOutcome.BLOCKED
        ):
            trace["policy_detail"] = _policy_detail(text)
        trace["replies"].append(reply)

    def execute(stage, command, *args):
        trace["stage"] = stage
        code, msg = command(*args)
        text = msg.decode(errors="replace") if isinstance(msg, bytes) else str(msg)
        record(stage, code, text)
        return code, text

    try:
        trace["stage"] = "resolve"
        targets = _public_mx(mx_host)
        if not targets:
            trace["reason"] = "non_public_mx"
            result = SmtpResult(SmtpOutcome.BLOCKED, 0, "", False, False)
        else:
            # Preserve address-family fallback only before the first SMTP reply.
            for index, target_ip in enumerate(targets):
                try:
                    result = _session(email, target_ip, timeout, provider, execute, mx_host, trace)
                    break
                except OSError:
                    if trace["replies"] or trace["stage"] != "connect" or index + 1 == len(targets):
                        raise
    except (OSError, smtplib.SMTPException) as exc:
        reason = _failure_reason(exc)
        trace["reason"] = reason
        accepted = any(r["stage"] == "target" and r["code"] == 250 for r in trace["replies"])
        outcome = SmtpOutcome.TIMEOUT if reason == "timeout" else SmtpOutcome.UNKNOWN
        result = SmtpResult(outcome, 250 if accepted else 0, "", False, False)
    if "reason" not in trace:
        trace["reason"] = _reply_reason(result, trace)
    trace["elapsed_ms"] = round((monotonic() - started) * 1000)
    trace["outcome"] = result.outcome.value
    logger.info("smtp_diagnostics", **trace)
    return replace(result, diagnostics=trace, raw_response=str(trace["replies"]))


def _failure_reason(exc):
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, socket.gaierror):
        return "mx_resolution_failed"
    if isinstance(exc, ConnectionRefusedError):
        return "connection_refused"
    if isinstance(exc, smtplib.SMTPServerDisconnected):
        # smtplib may wrap a socket timeout while reading a reply.
        return "timeout" if isinstance(exc.__context__, TimeoutError) else "disconnected"
    if isinstance(exc, ConnectionError):
        return "disconnected"
    if isinstance(exc, smtplib.SMTPException):
        return "protocol_error"
    if exc.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH):
        return "network_unreachable"
    return "network_error"


def _reply_reason(result, trace):
    if result.outcome == SmtpOutcome.CATCH_ALL:
        return "accept_all_observed"
    if result.outcome == SmtpOutcome.RECIPIENT_LIMIT:
        return "recipient_limit"
    elif result.outcome == SmtpOutcome.UNKNOWN and result.smtp_code == 250:
        return "inconclusive_controls"
    elif result.smtp_code == 251:
        return "forwarding"
    elif result.smtp_code == 252:
        return "cannot_verify"
    elif result.outcome == SmtpOutcome.UNKNOWN and trace["replies"]:
        return "inconclusive_" + trace["replies"][-1]["stage"]
    return result.outcome.value


@contextmanager
def _connection(timeout):
    server = smtplib.SMTP(timeout=timeout)
    try:
        yield server
    finally:
        try:
            if server.sock is not None:
                server.quit()
        except OSError:  # Includes SMTPException. QUIT cannot change a completed RCPT.
            pass
        finally:
            try:
                server.close()
            except OSError:
                pass


def _domain_controls(domain, mx_host, probe, trace):
    """Serialize only controls for the same domain, never target RCPT checks."""
    mx = mx_host.lower().rstrip(".")
    ttl = min(_CONTROL_TTL_SECONDS, settings.SMTP_TTL_DAYS * 86400)
    with _control_guard:
        # The owner and waiters hold strong references until they finish.
        lock = _control_locks.setdefault(domain, threading.Lock())
    with lock:
        with _control_guard:
            cached = _controls.get(domain)
            if cached:
                expires, host, catch_all = cached
                if ttl > 0 and host == mx and expires > monotonic():
                    _controls.move_to_end(domain)
                    trace["control_source"] = "domain_cache"
                    outcome = SmtpOutcome.CATCH_ALL if catch_all else SmtpOutcome.VALID
                    return SmtpResult(outcome, 250, "", catch_all, False)
                del _controls[domain]

        trace["control_source"] = "live"
        result = probe()
        if result.probe_mismatch:
            # A split decision needs independent confirmation on each target.
            retry = probe()
            logger.info("smtp_probe_retry", mx=mx_host, outcome=retry.outcome.value)
            return retry
        if (ttl > 0 and result.outcome in (SmtpOutcome.VALID, SmtpOutcome.CATCH_ALL)
                and not trace.get("policy_detail")
                and not any(400 <= r["code"] < 500 for r in trace["replies"])):
            with _control_guard:
                _controls[domain] = (monotonic() + ttl, mx, result.catch_all_outcome)
                if len(_controls) > _CONTROL_CACHE_LIMIT:
                    _controls.popitem(last=False)
        return result


def _session(email, target_ip, timeout, provider, execute, mx_host, trace) -> SmtpResult:
    """Run controls only after target acceptance. Repeat a split decision once."""
    local, domain = email.rsplit("@", 1)
    domain = wire_domain(domain).lower().rstrip(".")
    email = f"{local}@{domain}"
    with _connection(timeout) as server:
        for stage, command, expected, args in (
            ("connect", server.connect, 220, (target_ip, 25)),
            ("helo", server.helo, 250, (HELO_DOMAIN,)),
            ("mail", server.mail, 250, (SENDER_EMAIL,)),
        ):
            code, text = execute(stage, command, *args)
            if code != expected:
                outcome = transport_failure(provider, code, text) or SmtpOutcome.UNKNOWN
                return SmtpResult(outcome, code, "", False, False)

        def recipient(stage: str, address: str) -> tuple[int, str]:
            return execute(stage, server.rcpt, address)

        target = recipient("target", email)
        if target[0] != 250 or provider in GATEWAYS:
            return _classify_outcome(*target, None, "", None, "", provider)
        if domain in {"gmail.com", "googlemail.com"}:
            # Never apply this shortcut to a custom domain hosted by Google.
            trace["control_source"] = "consumer_gmail"
            outcome = SmtpOutcome.VALID if provider in ("Google", "Google Workspace") else SmtpOutcome.UNKNOWN
            return SmtpResult(outcome, 250, "", False, False)

        def control(stage: str, address: str) -> tuple[int, str]:
            # Exchange may only allow one RCPT in an envelope. End the previous
            # envelope without sending DATA, then start the next on this connection.
            if provider in ("Microsoft 365", "Outlook.com"):
                for label, command, args in (("reset", server.rset, ()),
                                             ("mail", server.mail, (SENDER_EMAIL,))):
                    code, _ = execute(label, command, *args)
                    if code != 250:
                        # Envelope failures are never evidence of a missing recipient.
                        return 0, ""
            return recipient(stage, address)

        def check_controls() -> SmtpResult:
            obvious = control("control_a", _random_email(domain))
            if obvious[0] != 250 and not _recipient_missing(*obvious, provider):
                return _classify_outcome(*target, *obvious, None, "", provider)
            realistic = control("control_b", _realistic_fake_email(domain))
            return _classify_outcome(*target, *obvious, *realistic, provider)

        return _domain_controls(domain, mx_host, check_controls, trace)


def _limited_check(email, mx, timeout):
    budget = budget_for(mx)
    if not budget.acquire(email):
        remaining = budget.pause_seconds()
        if settings.SMTP_CHECKS_PAUSED or remaining:
            reason = "checks_paused" if settings.SMTP_CHECKS_PAUSED else "provider_paused"
            deferred = not settings.SMTP_CHECKS_PAUSED and budget.rate_paused()
            outcome = SmtpOutcome.RATE_LIMITED if deferred else SmtpOutcome.BLOCKED
            if deferred:
                reason = "rate_cooldown"
            return SmtpResult(outcome, 0, "", False, False, {
                "provider": detect_provider(mx), "version": SMTP_EVIDENCE_VERSION,
                "replies": [], "stage": "queue", "reason": reason, "outcome": outcome.value,
                "remaining_seconds": remaining,
            })
        return SmtpResult(SmtpOutcome.RATE_LIMITED, 0, "", False, False, {
            "provider": detect_provider(mx), "version": SMTP_EVIDENCE_VERSION,
            "replies": [], "stage": "queue", "reason": "local_capacity", "outcome": "rate_limited",
            "remaining_seconds": budget.recovery_wait(email),
        })
    result = None
    effective = timeout if timeout is not None else budget.timeout(SMTP_TIMEOUT)
    try:
        result = _smtp_check(email, mx, effective)
        if result.diagnostics.get("policy_detail"):
            budget.observe_block(result.diagnostics["policy_detail"], result.diagnostics)
            result.diagnostics["remaining_seconds"] = budget.pause_seconds()
        result.diagnostics["timeout_seconds"] = effective
        return result
    finally:
        budget.release(result, effective, email)
        if result and result.smtp_code == 421:
            result.diagnostics["remaining_seconds"] = budget.pause_seconds()


def verify_smtp(email: str, mx_records: List[str], timeout: Optional[int] = None) -> SmtpResult:
    """
    Verify an email address via SMTP using the provided MX records.

    Args:
        email: The email address to verify
        mx_records: List of MX hostnames sorted by priority (lowest first)
        timeout: Optional timeout override in seconds (uses global SMTP_TIMEOUT if not provided)

    Returns:
        SmtpResult with outcome, code, response, and catch_all flag
    """
    if not mx_records:
        return SmtpResult(
            outcome=SmtpOutcome.UNKNOWN,
            smtp_code=0,
            raw_response="No MX records provided",
            catch_all_outcome=False,
            probe_mismatch=False,
        )

    attempts = []
    last_result = None
    recipient_attempted = False
    for index, mx in enumerate(mx_records[:SMTP_MAX_MX_TO_TRY]):
        # With delayed retries enabled, try the next MX instead of hammering the same host.
        retries = 0 if settings.SMTP_RETRY_ENABLED and settings.SMTP_RETRY_MAX_ATTEMPTS > 0 else SMTP_RETRIES
        for attempt in range(retries + 1):
            try:
                result = _limited_check(email, mx, timeout)
            except Exception as exc:
                logger.error("smtp_internal_error", error_type=type(exc).__name__)
                result = SmtpResult(SmtpOutcome.UNKNOWN, 0, "", False, False, {
                    "provider": detect_provider(mx), "version": SMTP_EVIDENCE_VERSION,
                    "replies": [], "reason": "internal_error", "outcome": "unknown",
                })
            trace = result.diagnostics
            if trace.get("stage") == "queue" and last_result is not None:
                # A local fallback deferral must not erase the first MX failure.
                previous = last_result.diagnostics
                previous["remaining_seconds"] = max(previous.get("remaining_seconds", 0),
                                                    trace.get("remaining_seconds", 0))
                return last_result
            recipient_attempted |= trace.get("stage") == "target" or any(
                r["stage"] == "target" for r in trace.get("replies", []))
            if recipient_attempted:
                trace["recipient_attempted"] = True
            if trace.get("remaining_seconds"):
                trace["retry_after_epoch"] = int(time.time()) + trace["remaining_seconds"]
            attempts.append({
                "mx_index": index, "attempt": attempt + 1, "code": result.smtp_code,
                **{key: trace[key] for key in ("provider", "stage", "elapsed_ms", "reason", "outcome", "timeout_seconds")
                   if key in trace},
            })
            trace.update(attempt=attempt + 1, mx_route=mx_route(mx_records), attempts=attempts)
            if result.smtp_code == 250 or result.outcome not in (SmtpOutcome.UNKNOWN, SmtpOutcome.TIMEOUT):
                return result
            if trace.get("reason") == "internal_error":
                return result
            # Prefer a real SMTP reply over a later connection failure.
            if result.smtp_code or not last_result or not last_result.smtp_code:
                last_result = result
            if result.smtp_code:
                break

    # All MX exhausted
    return last_result or SmtpResult(
        outcome=SmtpOutcome.UNKNOWN,
        smtp_code=0,
        raw_response="All MX records exhausted",
        catch_all_outcome=False,
        probe_mismatch=False,
    )


async def async_verify_smtp(email: str, mx_records: List[str], timeout: Optional[int] = None) -> SmtpResult:
    """
    Asynchronously verify an email address via SMTP.

    Args:
        email: The email address to verify
        mx_records: List of MX hostnames sorted by priority
        timeout: Optional timeout override in seconds

    Returns:
        SmtpResult with outcome, code, response, and catch_all flag
    """
    return await asyncio.to_thread(verify_smtp, email, mx_records, timeout)
