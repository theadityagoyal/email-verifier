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
    monkeypatch.setattr(policy.settings, "SMTP_CHECKS_PAUSED", False)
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


def test_global_pause_never_connects(monkeypatch):
    monkeypatch.setattr(policy.settings, "SMTP_CHECKS_PAUSED", True)
    monkeypatch.setattr(smtp, "_smtp_check", lambda *args: pytest.fail("paused"))
    result = smtp.verify_smtp("qa@example.org", ["mx.example.org"])
    assert result.diagnostics["reason"] == "checks_paused"
    assert not policy.needs_retry(result.outcome.value, result.diagnostics)


def test_cooldown_window(monkeypatch):
    monkeypatch.setattr(policy, "_budgets", {})
    monkeypatch.setattr(policy.settings, "SMTP_CHECKS_PAUSED", False)
    clock = [0.]
    monkeypatch.setattr(policy, "monotonic", lambda: clock[0])
    b = policy.budget_for("tenant.mail.protection.outlook.com")
    b.observe_block("policy")
    clock[0] += 62
    for _ in range(2):
        b.observe_block("policy")
    assert not b.pause_seconds()
    b.observe_block("policy")
    assert not b.acquire()
    assert "tenant" not in str(policy.provider_health())
    assert policy.provider_health()[0]["provider"] == "Microsoft 365"
    assert not policy.budget_for("smtp.google.com").pause_seconds()
    clock[0] += policy.settings.SMTP_POLICY_COOLDOWN + 1
    assert b.acquire()
    b.release(None, 6)


def test_private_mx_is_not_contacted(monkeypatch):
    monkeypatch.setattr(smtp.socket, "getaddrinfo", lambda *a, **kw: [
        (None, None, None, None, (ip, 25)) for ip in ("127.0.0.1", "10.0.0.1", "::1", "169.254.169.254")])
    monkeypatch.setattr(smtp, "_session", lambda *args: pytest.fail("private destination"))
    result = smtp._smtp_check("qa@example.org", "mx.example.org", 3)
    assert result.diagnostics["reason"] == "non_public_mx"
    assert not policy.needs_retry(result.outcome.value, result.diagnostics)


def test_identity_dns(monkeypatch):
    from types import SimpleNamespace
    from services.smtp_health import inspect_identity
    monkeypatch.setattr(policy.settings, "SMTP_HELO_DOMAIN", "smtp.example.org")
    monkeypatch.setattr(policy.settings, "SMTP_SENDER_EMAIL", "qa@example.org")
    records = {"A": ["8.8.8.8"], "PTR": ["smtp.example.org."],
               "TXT": [SimpleNamespace(strings=[b"v=spf1 ", b"-all"])]}
    def resolve(name, kind):
        return records[kind]
    assert inspect_identity(resolve) == {"forward": "public", "reverse": "matched", "sender_spf": "one record"}
    records["PTR"] = ["other.example.org."]
    records["TXT"] *= 2
    assert inspect_identity(resolve)["reverse"] == "mismatch"
    assert inspect_identity(resolve)["sender_spf"] == "multiple"


def test_mx_only_pins_public_addresses(monkeypatch):
    monkeypatch.setattr(smtp.socket, "getaddrinfo", lambda *a, **kw: [
        (None, None, None, None, (ip, 25)) for ip in ("::1", "8.8.8.8", "10.0.0.1", "1.1.1.1")])
    assert smtp._public_mx("mx.example.org") == ["8.8.8.8", "1.1.1.1"]
