"""Bulk counters are per normalized, unique address, not per input row."""
from models.models import EmailStatus


def cache_hit_rate(reused, processed):
    # Integer half-up rounding to one decimal, shared with the UI.
    if not processed or not 0 <= reused <= processed:
        return 0.0
    return ((reused * 2000 + processed) // (2 * processed)) / 10


def progress_percent(processed, total):
    return max(0, min(100, processed * 100 // total)) if total else 0


def check_reuse(result):
    dns = bool(result.dns_check_applicable and result.dns_reused)
    smtp = bool(result.smtp_check_applicable and result.smtp_reused)
    reused = bool(
        result.record_existed and (dns or smtp)
        and result.status not in (EmailStatus.processing, EmailStatus.error)
        and (not result.dns_check_applicable or dns)
        and (not result.smtp_check_applicable or smtp)
    )
    return int(reused), int(dns), int(smtp)
