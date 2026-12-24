import pytest

from validators import smtp_policy as policy, smtp_validator as smtp


@pytest.mark.parametrize("outcome", ["timeout", "greylisted", "recipient_limit", "rate_limited", "temp_failure"])
def test_defer_transient(outcome):
    assert policy.needs_retry(outcome, None)


def test_controls_and_network_failures():
    assert policy.needs_retry("unknown", {"reason": "disconnected"})
    assert policy.needs_retry("unknown", {"replies": [{"stage": "control_a", "code": 451}]})
    assert not policy.needs_retry("unknown", {"replies": [{"code": 451, "signal": "blocked"}]})
    assert not policy.needs_retry("unknown", {"reason": "internal_error"})
    assert not policy.needs_retry("blocked", {"replies": [{"code": 450}]})
    assert not policy.needs_retry("invalid", {"reason": "timeout"})


def test_limits_and_timeout_adapt_per_provider(monkeypatch):
    monkeypatch.setattr(policy, "_budgets", {})
    clock = [0.]
    monkeypatch.setattr(policy, "monotonic", lambda: clock[0])
    for key, value in (("SMTP_PROVIDER_CONCURRENCY", 1), ("SMTP_PROVIDER_WAIT", 0),
                       ("SMTP_PROVIDER_STARTS_PER_SECOND", 1), ("SMTP_ADAPTIVE_MAX_TIMEOUT", 12),
                       ("SMTP_TIMEOUT_TRUSTED", 2)):
        monkeypatch.setattr(policy.settings, key, value)
    budget = policy.budget_for("mail.protonmail.ch")
    assert budget is policy.budget_for("mailsec.protonmail.ch")
    assert budget.acquire()
    clock[0] = 2
    assert not budget.acquire()
    budget.release(smtp.SmtpResult(smtp.SmtpOutcome.TIMEOUT, 0, "", False, False), 6)
    assert budget.timeout(6) == 9
    assert policy.budget_for("mx01.mail.icloud.com").timeout(6) == 6
    assert budget.acquire()
    budget.release(smtp.SmtpResult(smtp.SmtpOutcome.VALID, 250, "", False, False,
                                   {"elapsed_ms": 400}), 9)
    assert 2 <= budget.timeout(6) < 9
    monkeypatch.setattr(smtp, "_smtp_check", lambda *args: pytest.fail("must not connect"))
    limited = smtp.verify_smtp("test@example.net", ["mail.protonmail.ch"])
    assert limited.diagnostics["reason"] == "local_capacity"
    assert limited.outcome == smtp.SmtpOutcome.RATE_LIMITED
    clock[0] += 1
    assert budget.acquire()
    budget.release(None, 6)
