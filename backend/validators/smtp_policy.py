"""Process-wide SMTP budgets shared by async requests, bulk threads and retries."""
from collections import deque
from threading import Condition
from time import monotonic, time
import json
from tempfile import NamedTemporaryFile
from pathlib import Path
import logging

from utils.config import settings
from validators.smtp_providers import detect_provider

_TRANSIENT = {"timeout", "greylisted", "recipient_limit", "rate_limited", "temp_failure"}
_NETWORK = {"timeout", "mx_resolution_failed", "connection_refused", "disconnected",
            "network_unreachable", "network_error"}


def needs_retry(outcome, trace):
    if trace and trace.get("policy_detail"):
        return False
    # A local queue pause has no remote verdict. Keep actual policy blocks final.
    if outcome == "blocked" and trace and trace.get("reason") == "provider_paused":
        return (trace.get("stage") == "queue" and not trace.get("replies")
                and (trace.get("remaining_seconds") or 0) > 0)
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
        self.blocks = deque(maxlen=3)
        self.pause_until = 0.
        self.last_block = None
        self.block_count = 0
        self.rate_until = 0.
        self.next_recovery_start = 0.
        self.rate_hits = 0
        self.penalty = 0
        self.successes = 0

    def acquire(self):
        deadline = monotonic() + settings.SMTP_PROVIDER_WAIT
        with self.condition:
            while True:
                now = monotonic()
                if settings.SMTP_CHECKS_PAUSED or max(self.pause_until, self.rate_until) > now:
                    return False
                if self.penalty and self.next_recovery_start > now:
                    return False
                while self.starts and self.starts[0] <= now - 1:
                    self.starts.popleft()
                scale = 2 ** self.penalty
                limited = len(self.starts) >= max(1, settings.SMTP_PROVIDER_STARTS_PER_SECOND // scale)
                if not limited and self.active < max(1, settings.SMTP_PROVIDER_CONCURRENCY // scale):
                    self.starts.append(now)
                    self.active += 1
                    if self.penalty:
                        self.next_recovery_start = now + self.recovery_interval()
                    return True
                if now >= deadline:
                    return False
                wait = deadline - now
                self.condition.wait(min(wait, self.starts[0] + 1 - now) if limited else wait)

    def pause_seconds(self):
        with self.condition:
            return max(0, int(max(self.pause_until, self.rate_until) - monotonic() + 0.999))

    def reduced(self):
        with self.condition:
            return self.penalty > 0

    def recovery_interval(self):
        """Start cautiously after a pause, then use observed clean replies."""
        with self.condition:
            if not self.penalty:
                return 0
            return 30 / (2 ** (self.successes // 5))

    def recovery_wait(self):
        with self.condition:
            if not self.penalty:
                return 0
            return max(0, int(self.next_recovery_start - monotonic() + 0.999))

    def rate_paused(self):
        with self.condition:
            return self.rate_until > monotonic() >= self.pause_until

    def observe_block(self, reason):
        with self.condition:
            now = monotonic()
            self.block_count += 1
            self.last_block = reason
            self.blocks.append(now)
            if reason in ("spamhaus", "ip_reputation") or (
                    len(self.blocks) == 3 and now - self.blocks[0] <= 60):
                self.pause_until = now + settings.SMTP_POLICY_COOLDOWN
                self.blocks.clear()
                self.condition.notify_all()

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
                # A recipient quota does not imply throttling of the whole provider.
                if result.smtp_code == 421 and result.outcome.value == "rate_limited":
                    now = monotonic()
                    self.rate_hits += 1
                    self.successes = 0
                    if now >= self.rate_until:
                        self.penalty = min(5, self.penalty + 1)
                        delay = min(3600, 300 * 2 ** (self.penalty - 1))
                        self.rate_until = now + delay
                if result.outcome.value == "timeout":
                    self.estimate = min(settings.SMTP_ADAPTIVE_MAX_TIMEOUT, timeout * 1.5)
                elif result.outcome.value in ("valid", "invalid", "catch_all"):
                    if self.penalty and not self.pause_seconds():
                        self.successes += 1
                        if self.successes >= 20:
                            self.penalty -= 1
                            self.successes = 0
                    seconds = result.diagnostics.get("elapsed_ms", 0) / 1000
                    self.estimate = timeout * 0.8 + (seconds * 2 + 1) * 0.2
            self.condition.notify_all()


# Unknown MX hosts share a bounded set of lanes to avoid unbounded domain state.
_budgets = {}
_lock = Condition()


def retry_lane(mx):
    provider = detect_provider(mx)
    return "Google" if provider == "Google Workspace" else provider


def budget_for(mx):
    provider = retry_lane(mx)
    key = provider if provider != "Other" else hash(mx.lower().rstrip(".")) % 64
    with _lock:
        if key not in _budgets:
            _budgets[key] = ProviderBudget()
        return _budgets[key]


def provider_health():
    """Only aggregate policy signals. Never return customer routes or addresses."""
    with _lock:
        budgets = list(_budgets.items())
    result = []
    for name, budget in budgets:
        with budget.condition:
            if budget.block_count or budget.rate_hits:
                result.append(dict(provider=name if isinstance(name, str) else "Other MX group",
                                   blocked=budget.block_count, rate_limits=budget.rate_hits,
                                   slowdown=2 ** budget.penalty,
                                   reason="rate_limited" if budget.rate_paused() or not budget.last_block else budget.last_block,
                                   remaining_seconds=budget.pause_seconds()))
    return result


def save_cooldowns(directory):
    """Keep named provider throttles across a graceful single-worker release."""
    with _lock:
        budgets = list(_budgets.items())
    states = {}
    for name, budget in budgets:
        if not isinstance(name, str):
            continue  # Hash lanes for unknown hosts are process-specific.
        with budget.condition:
            if budget.pause_seconds() or budget.penalty:
                offset = time() - monotonic()
                states[name] = dict(policy_until=budget.pause_until + offset,
                                    rate_until=budget.rate_until + offset,
                                    reason=budget.last_block, penalty=budget.penalty,
                                    successes=budget.successes)
    path = directory / ".provider-pauses.json"
    if not states and not path.exists():
        return
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", dir=directory, delete=False) as temp:
            json.dump(states, temp)
        Path(temp.name).replace(path)
    except OSError:
        logging.getLogger(__name__).exception("Could not save provider pauses")


def restore_cooldowns(directory):
    path = directory / ".provider-pauses.json"
    if not path.is_file():
        return
    try:
        states = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(states, dict) or len(states) > 64:
            raise ValueError("Invalid provider state")
        for state in states.values():
            if not isinstance(state, dict) or not all(isinstance(state.get(field), (float, int))
                    for field in ("policy_until", "rate_until", "penalty", "successes")):
                raise ValueError("Invalid pause")
    except (OSError, ValueError):
        logging.getLogger(__name__).exception("Could not read provider pauses")
        return
    now, clock = time(), monotonic()
    for name, state in states.items():
        pause = max(0, min(86400, state["policy_until"] - now))
        rate = max(0, min(3600, state["rate_until"] - now))
        penalty = min(5, max(0, int(state["penalty"])))
        if not (pause or rate or penalty):
            continue
        with _lock:
            budget = _budgets.setdefault(name, ProviderBudget())
        with budget.condition:
            if pause:
                budget.pause_until = max(budget.pause_until, clock + pause)
                budget.last_block = state.get("reason") or "policy"
                budget.block_count = max(budget.block_count, 1)
            if penalty or rate:
                budget.rate_until = max(budget.rate_until, clock + rate)
                budget.rate_hits = max(budget.rate_hits, 1)
                budget.penalty = max(budget.penalty, penalty)
                budget.successes = min(19, max(0, int(state.get("successes", 0))))
