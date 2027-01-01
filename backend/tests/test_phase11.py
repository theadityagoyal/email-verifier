import csv
import io
from utils.timezone import utc_now_naive
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from dns.resolver import LifetimeTimeout

from api.v1.endpoints import bulk, dashboard
from services import email_service
from tasks import retry_scheduler as scheduler
from validators import smtp_policy as policy, smtp_validator as smtp


def test_421_stops_connections_and_backs_off(monkeypatch):
    monkeypatch.setattr(policy, "_budgets", {})
    monkeypatch.setattr(policy.settings, "SMTP_CHECKS_PAUSED", False)
    clock = [10.]
    monkeypatch.setattr(policy, "monotonic", lambda: clock[0])
    route = "gmail-smtp-in.l.google.com"
    limited = Mock(side_effect=lambda *args: smtp.SmtpResult(
        smtp.SmtpOutcome.RATE_LIMITED, 421, "", False, False,
        {"reason": "rate_limited", "stage": "connect"}))
    monkeypatch.setattr(smtp, "_smtp_check", limited)
    first = smtp.verify_smtp("qa@example.org", [route])
    assert first.diagnostics["remaining_seconds"] == 300
    for _ in range(10000):
        deferred = smtp.verify_smtp("qa@example.org", ["aspmx.l.google.com"])
        assert deferred.diagnostics["reason"] == "rate_cooldown"
        assert deferred.smtp_code == 0
        assert policy.needs_retry(deferred.outcome.value, deferred.diagnostics)
    assert limited.call_count == 1
    assert policy.budget_for("mx.zoho.eu").pause_seconds() == 0
    clock[0] += 301
    assert smtp.verify_smtp("qa@example.org", [route]).diagnostics["remaining_seconds"] == 600
    assert policy.provider_health()[0]["slowdown"] == 4
    clock[0] += 601
    b = policy.budget_for(route)
    for _ in range(40):
        clock[0] += max(2, b.recovery_wait())
        assert b.acquire()
        b.release(smtp.SmtpResult(smtp.SmtpOutcome.VALID, 250, "", False, False), 6)
        if b.penalty:
            assert not b.acquire()
            assert b.recovery_wait() > 0
    assert b.penalty == 0


def test_mailbox_quota_does_not_pause_provider():
    budget = policy.ProviderBudget()
    budget.active = 1
    budget.release(smtp.SmtpResult(smtp.SmtpOutcome.RATE_LIMITED, 550, "", False, False), 6)
    assert budget.pause_seconds() == 0


@pytest.mark.asyncio
async def test_optional_txt_timeout():
    assert await email_service.optional_record(AsyncMock(side_effect=LifetimeTimeout()), "example.org") is None
    assert await email_service.optional_record(AsyncMock(return_value=None), "example.org") is False
    assert await email_service.optional_record(AsyncMock(return_value="v=spf1"), "example.org") is True


@pytest.mark.asyncio
async def test_retry_does_not_consume_attempt_during_cooldown(monkeypatch):
    monkeypatch.setattr(scheduler.settings, "SMTP_CHECKS_PAUSED", False)
    db = AsyncMock()
    db.__aenter__.return_value = db
    monkeypatch.setattr(scheduler, "AsyncSessionLocal", lambda: db)
    rows = [SimpleNamespace(id=i, email="qa@example.org", domain="example.org", mx_host=mx,
                            mx_records=[mx], attempt=1, max_attempts=4, job_id="job")
            for i, mx in enumerate(["paused", "available"])]
    monkeypatch.setattr(scheduler, "_fetch_due_retries", AsyncMock(return_value=rows))
    monkeypatch.setattr(scheduler, "budget_for", lambda mx: SimpleNamespace(
        pause_seconds=lambda: 300 if mx == "paused" else 0))
    leased = await scheduler._claim_due_retries(1)
    assert [row.id for row in leased] == [1]
    assert rows[0].attempt == 1 and rows[0].next_retry_at > utc_now_naive()
    db.commit.assert_awaited_once()


def test_split_preserves_source_and_skips_ambiguous_lists():
    data = b'Email,Phone\r\n"a@example.org, b@example.org",00123\r\na@example.org,7\r\nbad@@example.org,9\r\n'
    preview = bulk._split_preview(data, "sample.csv")
    assert preview["multiple"] == 2 and preview["splittable"] == 1
    assert preview["review"] == [4] and preview["expandedDuplicates"] == 1
    expanded = bulk._split_preview(data, "sample.csv", True)
    rows = list(csv.reader(io.StringIO(expanded.decode())))
    assert rows[1:3] == [["a@example.org", "00123"], ["b@example.org", "00123"]]
    assert rows[-1] == ["bad@@example.org", "9"]


def test_legacy_invalid_reason_and_errors_are_distinct():
    row = dict(email="bad@@example.org", domain=None, syntax_valid=False, verified_at=None)
    assert dashboard._email_row(dict(row, status="invalid")).reason_code == "SYNTAX_INVALID"
    assert dashboard._email_row(dict(row, status="error")).reason_code is None
    assert email_service._build_invalid_response(row["email"], False).reason_code == "SYNTAX_INVALID"


def test_queued_cooldown_uses_remaining_pause_without_restarting_backoff(monkeypatch):
    from services.email_service import _first_retry_delay, settings
    monkeypatch.setattr(settings, "SMTP_RETRY_INITIAL_DELAY", 300)
    monkeypatch.setattr(settings, "SMTP_RETRY_MAX_DELAY", 900)
    assert _first_retry_delay({"reason": "rate_cooldown", "remaining_seconds": 42}) == 42
    assert _first_retry_delay({"reason": "rate_cooldown", "remaining_seconds": 1200}) == 1200
    assert _first_retry_delay({"reason": "rate_limited", "remaining_seconds": 42}) == 300
    assert _first_retry_delay(None) == 300
