import smtplib
import re
import asyncio
import secrets
import string
from typing import List, Optional
from dataclasses import dataclass
from enum import Enum
from utils.config import settings
from utils.logging import get_logger

logger = get_logger(__name__)

# ── Settings ──
SENDER_EMAIL = settings.SMTP_SENDER_EMAIL
HELO_DOMAIN = settings.SMTP_HELO_DOMAIN
SMTP_TIMEOUT = settings.SMTP_TIMEOUT
SMTP_RETRIES = settings.SMTP_RETRIES
SMTP_MAX_MX_TO_TRY = settings.SMTP_MAX_MX_TO_TRY


class SmtpOutcome(str, Enum):
    """
    Raw SMTP transaction outcome.

    IMPORTANT: Derived bools for backward compat:
      - smtp_valid = outcome in (VALID, CATCH_ALL)
      - catch_all = catch_all_outcome (True only for CATCH_ALL)

    Policy failures and inconsistent probe replies cannot confirm a mailbox.
    """
    VALID = "valid"              # 250 on target RCPT, 5xx on random probe
    INVALID = "invalid"          # 5xx on target RCPT (mailbox not found, etc.)
    CATCH_ALL = "catch_all"      # 250 on target RCPT AND 250 on random probe
    GREYLISTED = "greylisted"    # 450/451 on target RCPT
    MAILBOX_FULL = "mailbox_full"  # 452 (mailbox full / quota exceeded)
    RATE_LIMITED = "rate_limited"  # 421 (service not available, too many connections)
    TEMP_FAILURE = "temp_failure"  # Other 4xx (transient server error)
    TIMEOUT = "timeout"          # Socket/connection timeout
    BLOCKED = "blocked"          # 550 with "blocked"/"blacklist" in text (heuristic)
    UNKNOWN = "unknown"          # Unexpected error / unrecognized code
    EVASION_SUSPECTED = "evasion_suspected"  # mixed probe responses


@dataclass(frozen=True)
class SmtpResult:
    """
    Structured result of an SMTP check.

    Fields:
        outcome: Classified SmtpOutcome enum
        smtp_code: Raw 3-digit SMTP reply code (0 if no code available)
        raw_response: Full SMTP response text (for debugging)
        catch_all_outcome: Random probe also accepted (True only for CATCH_ALL)
        probe_mismatch: The two controls gave conflicting mailbox signals.
    """
    outcome: SmtpOutcome
    smtp_code: int
    raw_response: str
    catch_all_outcome: bool
    probe_mismatch: bool


def _is_permanent_error(smtp_code: int) -> bool:
    """Determine if an SMTP status code indicates a permanent failure."""
    return 500 <= smtp_code < 600


def _is_temporary_error(smtp_code: int) -> bool:
    """Determine if an SMTP status code indicates a temporary failure."""
    return 400 <= smtp_code < 500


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


def _policy_failure(text: str) -> bool:
    return any(token in text.lower() for token in (
        "blocked", "blacklist", "5.7.", "policy", "access denied", "spam", "relay denied",
    ))


def _recipient_missing(code: int | None, text: str) -> bool:
    # Generic 5xx errors may refer to the sender, quota or session limits.
    if code not in (550, 553) or _policy_failure(text):
        return False
    status = re.search(r"\b5[.]\d+[.]\d+\b", text)
    if status:
        return status.group() == "5.1.1"
    return any(
        token in text.lower() for token in (
            "user unknown", "unknown user", "no such user", "mailbox does not exist",
            "user does not exist", "recipient does not exist", "account does not exist",
            "recipient unknown", "unknown recipient", "mailbox not found", "no such mailbox",
            "recipient not found", "address not found",
        )
    )


def _classify_outcome(
    target_code: int,
    target_text: str,
    obvious_code: int | None,
    obvious_text: str,
    realistic_code: int | None,
    realistic_text: str,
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
    if target_code == 250:
        details = (f"{target_text} | obvious {obvious_code}: {obvious_text}"
                   f" | realistic {realistic_code}: {realistic_text}")
        if obvious_code == realistic_code == 250:
            return SmtpResult(SmtpOutcome.CATCH_ALL, 250, details, True, False)
        missing_a = _recipient_missing(obvious_code, obvious_text)
        missing_b = _recipient_missing(realistic_code, realistic_text)
        if missing_a and missing_b:
            return SmtpResult(SmtpOutcome.VALID, 250, details, False, False)
        if (missing_a and realistic_code == 250) or (missing_b and obvious_code == 250):
            return SmtpResult(SmtpOutcome.EVASION_SUSPECTED, 250, details, False, True)
        return SmtpResult(SmtpOutcome.UNKNOWN, 250, details, False, False)

    if target_code in (450, 451):
        return SmtpResult(
            outcome=SmtpOutcome.GREYLISTED,
            smtp_code=target_code,
            raw_response=target_text,
            catch_all_outcome=False,
            probe_mismatch=False,
        )

    # Mailbox full / quota exceeded (452)
    if target_code == 452 or (target_code == 552 and "5.2.2" in (target_text or "")):
        return SmtpResult(
            outcome=SmtpOutcome.MAILBOX_FULL,
            smtp_code=target_code,
            raw_response=target_text,
            catch_all_outcome=False,
            probe_mismatch=False,
        )

    # Rate limiting / service unavailable
    if target_code == 421:
        return SmtpResult(
            outcome=SmtpOutcome.RATE_LIMITED,
            smtp_code=421,
            raw_response=target_text,
            catch_all_outcome=False,
            probe_mismatch=False,
        )

    # Other 4xx = temporary failure
    if _is_temporary_error(target_code):
        return SmtpResult(
            outcome=SmtpOutcome.TEMP_FAILURE,
            smtp_code=target_code,
            raw_response=target_text,
            catch_all_outcome=False,
            probe_mismatch=False,
        )

    # 5xx permanent failures
    if _is_permanent_error(target_code):
        # Heuristic: 550 with "blocked"/"blacklist" in text
        if _policy_failure(target_text):
            return SmtpResult(
                outcome=SmtpOutcome.BLOCKED,
                smtp_code=target_code,
                raw_response=target_text,
                catch_all_outcome=False,
                probe_mismatch=False,
            )
        return SmtpResult(
            outcome=SmtpOutcome.INVALID if _recipient_missing(target_code, target_text) else SmtpOutcome.UNKNOWN,
            smtp_code=target_code,
            raw_response=target_text,
            catch_all_outcome=False,
            probe_mismatch=False,
        )

    return SmtpResult(
        outcome=SmtpOutcome.UNKNOWN,
        smtp_code=target_code,
        raw_response=target_text,
        catch_all_outcome=False,
        probe_mismatch=False,
    )


def _smtp_check(
    email: str,
    mx_host: str,
    timeout: int,
) -> SmtpResult:
    """Run controls only after target acceptance. Repeat a split decision once."""
    domain = email.rsplit("@", 1)[1]
    with smtplib.SMTP(timeout=timeout) as server:
        for command, expected, args in (
            (server.connect, 220, (mx_host, 25)),
            (server.helo, 250, (HELO_DOMAIN,)),
            (server.mail, 250, (SENDER_EMAIL,)),
        ):
            code, msg = command(*args)
            if code != expected:
                return SmtpResult(SmtpOutcome.UNKNOWN, code, str(msg), False, False)

        def recipient(address: str) -> tuple[int, str]:
            code, msg = server.rcpt(address)
            return code, msg.decode(errors="replace") if isinstance(msg, bytes) else str(msg)

        target = recipient(email)
        if target[0] != 250:
            return _classify_outcome(*target, None, "", None, "")

        def check_controls() -> SmtpResult:
            obvious = recipient(_random_email(domain))
            if obvious[0] != 250 and not _recipient_missing(*obvious):
                return _classify_outcome(*target, *obvious, None, "")
            realistic = recipient(_realistic_fake_email(domain))
            return _classify_outcome(*target, *obvious, *realistic)

        first = check_controls()
        if not first.probe_mismatch:
            return first
        retry = check_controls()
        logger.info("smtp_probe_retry", mx=mx_host, outcome=retry.outcome.value)
        return retry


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

    effective_timeout = timeout if timeout is not None else SMTP_TIMEOUT
    last_exception = None
    last_result = None
    for mx in mx_records[:SMTP_MAX_MX_TO_TRY]:
        for attempt in range(SMTP_RETRIES + 1):
            try:
                result = _smtp_check(email, mx, effective_timeout)
                # A target accepted with inconclusive controls stays unconfirmed.
                last_result = result
                if result.outcome != SmtpOutcome.UNKNOWN or result.smtp_code == 250:
                    return result
                # Otherwise try the next MX for an inconclusive response.
                break
            except Exception as e:
                last_exception = e
                if attempt == SMTP_RETRIES:
                    logger.debug("smtp_final_attempt_failed",
                                mx=mx, attempt=attempt + 1, error=str(e))
                    break
                logger.debug("smtp_retry_attempt",
                            mx=mx, attempt=attempt + 1, error=str(e))
                continue

        if last_exception:
            logger.debug("smtp_moving_to_next_mx", mx=mx, error=str(last_exception))
            continue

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