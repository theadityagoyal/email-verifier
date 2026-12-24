"""Classify the connected MX and RCPT evidence, never the address brand alone."""
import re
from enum import Enum

SMTP_EVIDENCE_VERSION = 4

class SmtpOutcome(str, Enum):
    """
    Raw SMTP transaction outcome.

    IMPORTANT: Derived bools for backward compat:
      - smtp_valid is True only for VALID
      - catch_all = catch_all_outcome (True only for CATCH_ALL)

    Policy failures and inconsistent probe replies cannot confirm a mailbox.
    """
    GATEWAY_ACCEPTED = "gateway_accepted"
    MAILBOX_DISABLED = "mailbox_disabled"
    VALID = "valid"              # 250 on target RCPT, 5xx on random probe
    INVALID = "invalid"          # 5xx on target RCPT (mailbox not found, etc.)
    CATCH_ALL = "catch_all"      # 250 on target RCPT AND 250 on random probe
    GREYLISTED = "greylisted"    # 450/451 on target RCPT
    MAILBOX_FULL = "mailbox_full"  # Explicit mailbox quota reply
    RECIPIENT_LIMIT = "recipient_limit"  # 452 4.5.3 on target or controls
    RATE_LIMITED = "rate_limited"  # 421 (service not available, too many connections)
    TEMP_FAILURE = "temp_failure"  # Other 4xx (transient server error)
    TIMEOUT = "timeout"          # Socket/connection timeout
    BLOCKED = "blocked"          # 550 with "blocked"/"blacklist" in text (heuristic)
    UNKNOWN = "unknown"          # Unexpected error / unrecognized code
    EVASION_SUSPECTED = "evasion_suspected"  # mixed probe responses


# These routes can acknowledge an address for filtering or rule processing
# without exposing the destination mailbox. Do not infer individual existence.
GATEWAYS = frozenset({"Mimecast", "Proofpoint", "Amazon SES"})

_MX_SUFFIXES = {
    "mail.protection.outlook.com": "Microsoft 365",
    "olc.protection.outlook.com": "Outlook.com",
    "aspmx.l.google.com": "Google Workspace",
    "smtp.google.com": "Google Workspace",
    "gmail-smtp-in.l.google.com": "Google",
    "yahoodns.net": "Yahoo",
    "mta.mail.yahoo.com": "Yahoo",
    "mail.icloud.com": "iCloud",
    "mimecast.com": "Mimecast",
    "pphosted.com": "Proofpoint",
    "ppe-hosted.com": "Proofpoint",
}
_EXACT_MX = {
    "mail.protonmail.ch": "Proton Mail",
    "mailsec.protonmail.ch": "Proton Mail",
    "smtp.secureserver.net": "GoDaddy",
    "mailstore1.secureserver.net": "GoDaddy",
}


def mx_route(records: list[str]) -> list[str]:
    """Compare the current priority-ordered MX list with the checked route."""
    return [host.lower().removesuffix(".") for host in records]


def detect_provider(mx_host: str) -> str:
    host = mx_host.lower().removesuffix(".")
    if host in _EXACT_MX:
        return _EXACT_MX[host]
    if re.fullmatch(r"inbound-smtp\.[a-z]{2}(?:-[a-z]+)+-\d+\.amazonaws\.com", host):
        return "Amazon SES"
    if re.fullmatch(r"(?:mx|smtpin)\d*\.zoho\.(?:com|eu|in|com\.au|jp|ca|com\.cn|sa)", host):
        return "Zoho"
    for suffix, provider in _MX_SUFFIXES.items():
        if host == suffix or host.endswith("." + suffix):
            return provider
    return "Other"


def enhanced_code(text: str) -> str | None:
    # Only the initial SMTP status field is authoritative. Ignore codes in
    # quoted errors, hostnames, URLs, diagnostic IDs and IP addresses.
    match = re.match(r"^\s*#?([245]\.\d{1,3}\.\d{1,3})(?=\s|$|:)", text)
    return match.group(1) if match else None


def recipient_limit(code, text):
    return code == 452 and enhanced_code(text) == "4.5.3"


def transport_failure(provider, code, text):
    """Signals valid at connection, sender or recipient stage."""
    msg = text.lower()
    status = enhanced_code(msg)
    if code in (421, 450, 451, 452, 550, 554) and (
        "rate limit" in msg or "too many connections" in msg
        or "receiving mail at a rate" in msg or "receiving email at a rate" in msg
        or (provider in ("Google", "Google Workspace") and status in ("4.7.28", "4.2.1"))
        or (provider == "Yahoo" and re.search(r"\[(?:tss|ts)\d+\]", msg))
        or (provider == "Mimecast" and "thread limit" in msg)
    ):
        return SmtpOutcome.RATE_LIMITED
    if 400 <= code < 600 and (
        (status or "").startswith(("5.7.", "4.7."))
        or any(token in msg for token in (
            "blocked", "blacklist", "policy", "access denied", "spam", "relay denied",
            "sender rejected", "sender address rejected", "authentication required",
            "not authorized", "unauthenticated", "relay access", "reputation",
            "relaying disallowed", "relay not permitted", "not permitted to relay",
        ))
        or (provider == "Mimecast" and "spf sender invalid" in msg)
    ):
        return SmtpOutcome.BLOCKED
    return None


def recipient_failure(provider: str, code: int, text: str) -> SmtpOutcome:
    """Interpret a non-250 RCPT reply. Only INVALID counts as a missing control."""
    msg = text.strip().lower()
    status = enhanced_code(msg)
    if recipient_limit(code, msg):
        return SmtpOutcome.RECIPIENT_LIMIT
    if (provider == "Microsoft 365" and code == 550 and
            re.match(r"^5\.4\.1\s+recipient address rejected:\s*access denied\b", msg)):
        return SmtpOutcome.INVALID
    if code in (450, 451) and ("greylist" in msg or "graylist" in msg or
            (provider == "Mimecast" and msg.startswith("internal resources are temporarily unavailable"))):
        return SmtpOutcome.GREYLISTED

    policy = transport_failure(provider, code, msg)
    if policy:
        return policy
    if code in (450, 452, 550, 552, 554) and (
        status in ("4.2.2", "5.2.2") or
        (not status and any(t in msg for t in ("mailbox full", "mailbox is full",
                                                "over quota", "quota exceeded")))
    ):
        return SmtpOutcome.MAILBOX_FULL
    if code in (550, 554) and status == "5.2.1" and any(
        t in msg for t in ("disabled", "inactive", "deactivated")
    ):
        return SmtpOutcome.MAILBOX_DISABLED
    if code == 421:
        return SmtpOutcome.RATE_LIMITED
    if 400 <= code < 500:
        # Yahoo and Mimecast also use 451 for capacity and connection failures.
        if provider == "Other" and code in (450, 451) and not status:
            return SmtpOutcome.GREYLISTED
        return SmtpOutcome.TEMP_FAILURE
    if code not in (550, 553, 554):
        return SmtpOutcome.UNKNOWN
    if any(t in msg for t in ("sender address", "mail from", "sender domain", "sender rejected")):
        return SmtpOutcome.UNKNOWN
    # Outlook consumer RCPT only. X.5.0 alone is a generic protocol status.
    if provider == "Outlook.com" and code == 550 and re.fullmatch(
        r"5\.5\.0\s+requested action not taken:\s*mailbox unavailable\.?"
        r"(?:\s+\(s2017062302\))?(?:\s+\[[^\]\r\n]+\])?", msg
    ):
        return SmtpOutcome.INVALID
    if status:
        return SmtpOutcome.INVALID if status == "5.1.1" else SmtpOutcome.UNKNOWN
    if provider == "Yahoo" and code in (553, 554) and re.search(
        r"\bthis user (?:doesn't|does not) have a yahoo\.com account\b", msg
    ):
        return SmtpOutcome.INVALID
    if provider == "Mimecast" and code == 550 and msg.rstrip(".") == "invalid recipient":
        return SmtpOutcome.INVALID
    # No provider-specific text guess for ambiguous gateway/policy replies.
    if provider in GATEWAYS or provider in ("iCloud", "Proton Mail", "GoDaddy", "Zoho") or code == 554:
        # These services can return ambiguous free-text refusals. Require
        # an explicit enhanced address code before declaring nonexistence.
        return SmtpOutcome.UNKNOWN
    if any(t in msg for t in (
        "user unknown", "unknown user", "no such user", "mailbox does not exist",
        "user does not exist", "recipient does not exist", "account does not exist",
        "recipient unknown", "unknown recipient", "mailbox not found", "no such mailbox",
        "recipient not found", "address not found",
    )):
        return SmtpOutcome.INVALID
    return SmtpOutcome.UNKNOWN
