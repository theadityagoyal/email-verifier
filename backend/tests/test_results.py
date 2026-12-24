"""Synthetic checks only. These tests never send mail or query DNS."""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from api.v1.endpoints.dashboard import _verdict, _day_start, _email_query, _activity
from validators.score_calculator import calculate_score, determine_status, determine_sub_status
from validators.smtp_validator import _classify_outcome
from validators.syntax_validator import validate_syntax, is_role_based


@pytest.mark.parametrize("domain,mx,valid,outcome,role,catch,expected", [
    (False, False, False, None, False, False, "invalid"),
    (True, False, False, None, False, False, "invalid"),
    (True, True, False, "invalid", False, False, "undeliverable"),
    (True, True, None, "timeout", False, False, "uncertain"),
    (True, True, None, "blocked", False, False, "uncertain"),
    (True, True, None, "mailbox_full", False, False, "risky"),
    (True, True, True, "valid", True, False, "deliverable"),
    (True, True, True, "catch_all", False, True, "unconfirmed"),
    (True, True, True, "valid", False, False, "deliverable"),
])
def test_score_boundaries(domain, mx, valid, outcome, role, catch, expected):
    facts = (True, domain, mx, valid, False, catch)
    score, _ = calculate_score(*facts, domain="gmail.com", smtp_outcome=outcome,
                               spf_valid=True, dmarc_valid=True, role_based=role)
    assert (score is None) if expected == "uncertain" else 0 <= score <= 100
    assert determine_status(*facts, score).value == expected


def test_role_cannot_hide_rejection():
    assert determine_sub_status(True, True, True, False, False, False, 10,
                                smtp_outcome="invalid", role_based=True) == "smtp_rejected"


def test_inconclusive_smtp():
    assert _classify_outcome(250, "", 451, "", 451, "").outcome.value == "unknown"
    assert _classify_outcome(550, "5.7.1 policy", 0, "", 0, "").outcome.value == "blocked"


def test_address_syntax():
    assert validate_syntax("o'neal@example.org")[0]
    assert not validate_syntax("abc..def@example.org")[0]
    assert is_role_based("support+inbox@example.org")
    assert not is_role_based("supportive@example.org")


def test_local_date_boundary():
    assert _day_start(7, datetime(2026, 12, 31, 18, 30)) == datetime(2026, 12, 26)
    assert _day_start(7, datetime(2026, 12, 31, 18, 29)) == datetime(2026, 12, 25)


def test_filter_validation():
    with pytest.raises(HTTPException):
        _email_query(None, None, None, False, 85, 10, None, None, None, None)
    with pytest.raises(HTTPException):
        _email_query(None, None, None, False, None, None, "2026-02-30", None, None, None)


def test_empty_activity_includes_all_days():
    import asyncio
    result = Mock()
    result.all.return_value = []
    db = SimpleNamespace(execute=AsyncMock(return_value=result))
    days = asyncio.run(_activity(7, db))
    assert len(days) == 7
    assert all(row["safe"] == row["unsafe"] == row["risky"] == 0 for row in days)


def test_pending_and_errors_do_not_qualify_domain_as_healthy():
    from services.domain_report import summarize
    row = dict(domain="example.test", total_emails=100, safe_count=4, risky_count=0,
               unsafe_count=0, disposable_count=0)
    assert summarize(row, _verdict)["verdict"] == "Low Sample"
    row["safe_count"] = 5
    assert summarize(row, _verdict)["verdict"] == "Healthy"
