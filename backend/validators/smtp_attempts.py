"""Keep transport failures separate from mailbox retries, including legacy rows."""
import json

# Initial failure plus four delayed checks, independent of recipient attempts.
MAX_TRANSPORT_FAILURES = 5


def before_recipient(trace):
    trace = trace or {}
    if trace.get("stage") not in {"resolve", "connect", "helo", "mail", "mx"}:
        return False
    # A failed second MX or an Exchange envelope reset must not hide a real RCPT.
    return not (trace.get("recipient_attempted") or
                any(r.get("stage") == "target" for r in trace.get("replies", [])))


def transport_record(trace, count):
    # The queue's existing last_response text stores the latest diagnostic.
    # Local reschedules leave it intact. A recipient result replaces it.
    return json.dumps(dict(transport_failures=count, stage=trace["stage"],
                           reason=trace.get("reason"), replies=trace.get("replies", [])))


def transport_count(value):
    if not value or not value.startswith("{"):
        return 0
    try:
        count = json.loads(value).get("transport_failures", 0)
        return count if isinstance(count, int) and 0 < count <= MAX_TRANSPORT_FAILURES else 0
    except (ValueError, AttributeError):
        return 0
