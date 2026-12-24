"""Process-wide SMTP budgets shared by async requests, bulk threads and retries."""
from collections import deque
from threading import Condition
from time import monotonic

from utils.config import settings
from validators.smtp_providers import detect_provider

_TRANSIENT = {"timeout", "greylisted", "recipient_limit", "rate_limited", "temp_failure"}
_NETWORK = {"timeout", "mx_resolution_failed", "connection_refused", "disconnected",
            "network_unreachable", "network_error"}


def needs_retry(outcome, trace):
    if outcome in _TRANSIENT:
        return True
    if outcome != "unknown" or not trace:
        return False
    return (trace.get("reason") in _NETWORK or
            any(400 <= r["code"] < 500 and r.get("signal") != "blocked"
                for r in trace.get("replies", [])))


class ProviderBudget:
    def __init__(self):
        self.condition = Condition()
        self.active = 0
        self.starts = deque()
        self.estimate = None

    def acquire(self):
        deadline = monotonic() + settings.SMTP_PROVIDER_WAIT
        with self.condition:
            while True:
                now = monotonic()
                while self.starts and self.starts[0] <= now - 1:
                    self.starts.popleft()
                limited = len(self.starts) >= settings.SMTP_PROVIDER_STARTS_PER_SECOND
                if not limited and self.active < settings.SMTP_PROVIDER_CONCURRENCY:
                    self.starts.append(now)
                    self.active += 1
                    return True
                if now >= deadline:
                    return False
                wait = deadline - now
                self.condition.wait(min(wait, self.starts[0] + 1 - now) if limited else wait)

    def timeout(self, base):
        # Start with the configured network timeout. Only shorten after measurements.
        floor = max(1, settings.SMTP_TIMEOUT_TRUSTED)
        ceiling = settings.SMTP_ADAPTIVE_MAX_TIMEOUT
        with self.condition:
            estimate = base if self.estimate is None else round(self.estimate, 2)
            return min(ceiling, max(floor, estimate))

    def release(self, result, timeout):
        with self.condition:
            self.active -= 1
            if result is not None:
                if result.outcome.value == "timeout":
                    self.estimate = min(settings.SMTP_ADAPTIVE_MAX_TIMEOUT, timeout * 1.5)
                elif result.outcome.value in ("valid", "invalid", "catch_all"):
                    seconds = result.diagnostics.get("elapsed_ms", 0) / 1000
                    self.estimate = timeout * 0.8 + (seconds * 2 + 1) * 0.2
            self.condition.notify_all()


# Unknown MX hosts share a bounded set of lanes to avoid unbounded domain state.
_budgets = {}
_lock = Condition()


def budget_for(mx):
    provider = detect_provider(mx)
    key = provider if provider != "Other" else hash(mx.lower().rstrip(".")) % 64
    with _lock:
        if key not in _budgets:
            _budgets[key] = ProviderBudget()
        return _budgets[key]
