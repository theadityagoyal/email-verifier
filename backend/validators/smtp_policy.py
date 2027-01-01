"""Process-wide SMTP budgets shared by async requests, bulk threads and retries."""
from collections import deque
from threading import Condition, Lock
from hashlib import sha256
from time import monotonic, time
import json
from tempfile import NamedTemporaryFile
from pathlib import Path
import logging
import structlog

from utils.config import settings
from validators.smtp_providers import detect_provider

logger = structlog.get_logger(__name__)
_directory = None
_snapshot_lock = Lock()
_CLEAN = {"valid", "invalid", "catch_all"}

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
    def __init__(self, name="Other"):
        self.name = name
        self.condition = Condition()
        self.active = 0
        self.next_start = 0.
        self.testing = False
        self.probe_required = False
        self.probe_failures = 0
        self.avoid = None
        self.avoid_until = 0.
        self.checked = self.clean = 0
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

    def acquire(self, email=None):
        deadline = monotonic() + settings.SMTP_PROVIDER_WAIT
        with self.condition:
            while True:
                now = monotonic()
                if settings.SMTP_CHECKS_PAUSED or max(self.pause_until, self.rate_until) > now:
                    return False
                if self.testing or self.next_recovery_start > now:
                    return False
                if self.probe_required and (self.active or
                        (self.avoids(email) and now < self.avoid_until)):
                    return False
                scale = 2 ** self.penalty
                if now >= self.next_start and self.active < max(1, settings.SMTP_PROVIDER_CONCURRENCY // scale):
                    # Never accumulate tokens while idle. Pace starts, not completions.
                    self.next_start = now + 1 / max(1, settings.SMTP_PROVIDER_STARTS_PER_SECOND // scale)
                    self.testing = self.probe_required
                    self.active += 1
                    if self.penalty or self.testing:
                        self.next_recovery_start = now + self.recovery_interval()
                    return True
                if now >= deadline:
                    return False
                wait = deadline - now
                self.condition.wait(min(wait, self.next_start - now) if self.next_start > now else wait)

    def pause_seconds(self):
        with self.condition:
            return max(0, int(max(self.pause_until, self.rate_until) - monotonic() + 0.999))

    def reduced(self):
        with self.condition:
            return self.penalty > 0 or self.probe_required

    def recovery_interval(self):
        """Start cautiously after a pause, then use observed clean replies."""
        with self.condition:
            if self.probe_required:
                return 30
            if not self.penalty:
                return 0
            return 30 / (2 ** (self.successes // 5))

    def avoids(self, email):
        return bool(self.avoid and email and self.avoid == sha256(email.casefold().encode()).hexdigest())

    def recovery_wait(self, email=None):
        with self.condition:
            until = self.next_recovery_start
            if self.avoids(email):
                until = max(until, self.avoid_until)
            return max(int(self.testing), int(until - monotonic() + 0.999))

    def rate_paused(self):
        with self.condition:
            return self.rate_until > monotonic() >= self.pause_until

    def _window(self, reason, stage, code, enhanced):
        now = time()
        self.probe_required = True
        self.next_recovery_start = 0
        self.probe_failures = 0
        event = dict(provider=self.name, start=now, end=now + self.pause_seconds(),
                     reason=reason, stage=stage, code=code, enhanced=enhanced,
                     penalty=self.penalty, recipient_checks=self.checked, qualifying=self.clean)
        self.checked = self.clean = 0
        return event

    def observe_block(self, reason, trace=None):
        window = None
        with self.condition:
            now = monotonic()
            self.block_count += 1
            self.last_block = reason
            self.blocks.append(now)
            if reason in ("spamhaus", "ip_reputation") or (
                    len(self.blocks) == 3 and now - self.blocks[0] <= 60):
                self.pause_until = now + settings.SMTP_POLICY_COOLDOWN
                self.blocks.clear()
                reply = ((trace or {}).get("replies") or [{}])[-1]
                window = self._window(reason, reply.get("stage"), reply.get("code"), reply.get("enhanced"))
                self.condition.notify_all()
        if window:
            _checkpoint(window)

    def timeout(self, base):
        # Start with the configured network timeout. Only shorten after measurements.
        floor = max(1, settings.SMTP_TIMEOUT_TRUSTED)
        ceiling = settings.SMTP_ADAPTIVE_MAX_TIMEOUT
        with self.condition:
            estimate = base if self.estimate is None else round(self.estimate, 2)
            return min(ceiling, max(floor, estimate))

    def release(self, result, timeout, email=None):
        window = None
        with self.condition:
            self.active -= 1
            test = self.testing
            self.testing = False
            checkpoint = test or self.reduced()
            passed = result is not None and result.outcome.value in _CLEAN
            if result is not None:
                replies = result.diagnostics.get("replies", [])
                if any(r["stage"] == "target" for r in replies):
                    self.checked += 1
                    self.clean += int(passed)
                # A recipient quota does not imply throttling of the whole provider.
                if result.smtp_code == 421 and result.outcome.value == "rate_limited":
                    now = monotonic()
                    self.rate_hits += 1
                    self.successes = 0
                    if now >= self.rate_until:
                        self.penalty = min(5, self.penalty + 1)
                        delay = min(3600, 300 * 2 ** (self.penalty - 1))
                        self.rate_until = now + delay
                        reply = (replies or [{}])[-1]
                        window = self._window("rate_limited", result.diagnostics.get("stage"),
                                              421, reply.get("enhanced"))
                if result.outcome.value == "timeout":
                    self.estimate = min(settings.SMTP_ADAPTIVE_MAX_TIMEOUT, timeout * 1.5)
                elif passed:
                    if self.penalty and not self.pause_seconds():
                        self.probe_required = False
                        self.successes += 1
                        if self.successes >= 20:
                            self.penalty -= 1
                            self.successes = 0
                            if not self.penalty:
                                self.next_recovery_start = 0.
                    seconds = result.diagnostics.get("elapsed_ms", 0) / 1000
                    self.estimate = timeout * 0.8 + (seconds * 2 + 1) * 0.2
            if test:
                if passed and not self.pause_seconds():
                    self.probe_required = False
                    self.avoid = None
                    self.probe_failures = 0
                    if not self.penalty:
                        self.next_recovery_start = 0.
                else:
                    delay = self.pause_seconds()
                    if not delay:
                        self.probe_failures = min(5, self.probe_failures + 1)
                        delay = min(300, 30 * 2 ** (self.probe_failures - 1))
                    self.next_recovery_start = monotonic() + delay
                    self.avoid = sha256(email.casefold().encode()).hexdigest() if email else None
                    # Allow a lone address to make progress after another backoff.
                    self.avoid_until = self.next_recovery_start + min(300, delay)
                logger.info("smtp_recovery_check", provider=self.name, passed=not self.probe_required,
                            wait_seconds=self.recovery_wait(), penalty=self.penalty)
            self.condition.notify_all()
        if checkpoint or window:
            _checkpoint(window)


# Unknown MX hosts share a bounded set of lanes to avoid unbounded domain state.
_budgets = {}
_lock = Condition()


def retry_lane(mx):
    provider = detect_provider(mx)
    return "Google" if provider == "Google Workspace" else provider


def budget_for(mx):
    provider = retry_lane(mx)
    # Stable shards let other MX cooldowns survive interpreter restarts too.
    key = provider if provider != "Other" else sha256(mx.lower().rstrip(".").encode()).digest()[0] % 64
    with _lock:
        if key not in _budgets:
            _budgets[key] = ProviderBudget(provider if isinstance(key, str) else f"other-{key}")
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


def start_cooldowns(directory):
    global _directory
    _directory = directory
    restore_cooldowns(directory)


def _checkpoint(window=None):
    if window:
        logger.info("smtp_cooldown_window", **window)
    if _directory is not None:
        save_cooldowns(_directory, window)


def save_cooldowns(directory, window=None):
    # Always snapshot after releasing individual provider locks.
    with _snapshot_lock:
        _save(directory)
        if window:
            try:
                with (directory / ".smtp-windows.jsonl").open("a", encoding="utf8") as out:
                    out.write(json.dumps(window) + "\n")
            except OSError:
                logger.exception("smtp_window_write_failed")


def _save(directory):
    with _lock:
        budgets = list(_budgets.items())
    states = {}
    for _, budget in budgets:
        with budget.condition:
            if budget.pause_seconds() or budget.reduced() or budget.checked:
                offset = time() - monotonic()
                states[budget.name] = dict(
                    policy_until=budget.pause_until + offset, rate_until=budget.rate_until + offset,
                    reason=budget.last_block, penalty=budget.penalty,
                    probe=budget.probe_required, failures=budget.probe_failures,
                    avoid=budget.avoid, avoid_until=budget.avoid_until + offset,
                    recovery_until=budget.next_recovery_start + offset,
                    checked=budget.checked, clean=budget.clean, successes=budget.successes)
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
        if not isinstance(states, dict) or len(states) > 128:
            raise ValueError("Invalid provider state")
        for state in states.values():
            if not isinstance(state, dict) or not all(isinstance(state.get(field), (float, int))
                    for field in ("policy_until", "rate_until", "penalty", "successes")):
                raise ValueError("Invalid pause")
            if any(not isinstance(state.get(field, 0), (float, int))
                   for field in ("recovery_until", "avoid_until", "checked", "clean", "successes", "failures")):
                raise ValueError("Invalid recovery")
    except (OSError, ValueError):
        logging.getLogger(__name__).exception("Could not read provider pauses")
        return
    now, clock = time(), monotonic()
    for name, state in states.items():
        pause = max(0, min(86400, state["policy_until"] - now))
        rate = max(0, min(3600, state["rate_until"] - now))
        penalty = min(5, max(0, int(state["penalty"])))
        probe = bool(state.get("probe", pause or rate or penalty))
        if not (pause or rate or penalty or probe or state.get("checked")):
            continue
        key = int(name[6:]) if name.startswith("other-") and name[6:].isdigit() else name
        with _lock:
            budget = _budgets.setdefault(key, ProviderBudget(name))
        with budget.condition:
            budget.checked = int(state.get("checked", 0))
            budget.clean = int(state.get("clean", 0))
            budget.probe_required = probe or bool(pause or rate)
            budget.avoid = state.get("avoid")
            budget.avoid_until = clock + max(0, min(86700, state.get("avoid_until", 0) - now))
            budget.probe_failures = min(5, max(0, int(state.get("failures", 0))))
            budget.next_recovery_start = clock + max(0, min(86400, state.get("recovery_until", 0) - now))
            if pause:
                budget.pause_until = max(budget.pause_until, clock + pause)
                budget.last_block = state.get("reason") or "policy"
                budget.block_count = max(budget.block_count, 1)
            if penalty or rate:
                budget.rate_until = max(budget.rate_until, clock + rate)
                budget.rate_hits = max(budget.rate_hits, 1)
                budget.penalty = max(budget.penalty, penalty)
                budget.successes = min(19, max(0, int(state.get("successes", 0))))
            if budget.reduced():
                logger.info("smtp_cooldown_restored", provider=name, penalty=penalty,
                            successes=budget.successes, remaining=budget.pause_seconds(), probe=budget.probe_required)
