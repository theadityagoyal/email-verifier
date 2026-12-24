"""Exercise SMTP decisions without contacting a mail server."""
from unittest.mock import MagicMock

import pytest

from validators import smtp_validator as smtp
from validators.score_calculator import calculate_score

OK = (250, b"2.1.5 OK")
MISSING = (550, b"5.1.1 No such user")
BLOCKED = (550, b"5.7.1 Policy denied")


def run_session(monkeypatch, replies, sender=OK, mx="mx.example.test"):
    client = MagicMock()
    client.__enter__.return_value = client
    client.connect.return_value = (220, b"ready")
    client.helo.return_value = OK
    client.mail.return_value = sender
    client.rcpt.side_effect = replies
    monkeypatch.setattr(smtp.smtplib, "SMTP", lambda **kwargs: client)
    result = smtp.verify_smtp("person@example.test", [mx])
    assert client.rcpt.call_count == len(replies)
    return result, [call.args[0] for call in client.rcpt.call_args_list]


@pytest.mark.parametrize("first", [(OK, MISSING), (MISSING, OK)])
@pytest.mark.parametrize("second,outcome,score", [
    ((MISSING, MISSING), "valid", 100),
    ((OK, OK), "catch_all", 70),
    ((MISSING, OK), "evasion_suspected", None),
    ((OK, BLOCKED), "unknown", None),
    (((451, b"try later"),), "unknown", None),
])
def test_split_decision(monkeypatch, first, second, outcome, score):
    result, addresses = run_session(monkeypatch, [OK, *first, *second])
    assert result.outcome.value == outcome
    assert len(set(addresses)) == len(addresses)
    assert all(16 <= len(a.split("@")[0]) <= 30 for a in addresses[1:])
    assert result.probe_mismatch == (outcome == "evasion_suspected")
    assert result.catch_all_outcome == (outcome == "catch_all")
    assert calculate_score(True, True, True, outcome in ("valid", "catch_all"),
                           False, result.catch_all_outcome, smtp_outcome=outcome,
                           probe_mismatch=result.probe_mismatch)[0] == score


@pytest.mark.parametrize("replies,outcome", [
    ([OK, MISSING, MISSING], "valid"),
    ([OK, OK, OK], "catch_all"),
    ([MISSING], "invalid"),
    ([BLOCKED], "blocked"),
    ([(550, b"5.1.10 ambiguous")], "unknown"),
    ([(550, b"Sender domain does not exist")], "unknown"),
    ([OK, (550, b"5.1.1"), (550, b"User unknown")], "valid"),
    ([(550, b"transaction failed")], "unknown"),
    ([(452, b"4.2.2 quota")], "mailbox_full"),
    ([OK, MISSING, BLOCKED], "unknown"),
    ([OK, BLOCKED], "unknown"),
    ([OK, MISSING, (552, b"5.2.2 quota")], "unknown"),
    ([OK, (421, b"slow down")], "unknown"),
])
def test_no_extra_probes(monkeypatch, replies, outcome):
    result, _ = run_session(monkeypatch, replies)
    assert result.outcome.value == outcome


def test_sender_failure_is_not_recipient_failure(monkeypatch):
    result, _ = run_session(monkeypatch, [], sender=MISSING)
    assert result.outcome == smtp.SmtpOutcome.UNKNOWN


DBEB = (550, b"5.4.1 Recipient address rejected: Access denied. [server timestamp]")
MS_MX = "tenant.mail.protection.outlook.com"


@pytest.mark.parametrize("host,expected", [
    (MS_MX.upper()+".", "Microsoft 365"),
    ("alt1.aspmx.l.google.com", "Google Workspace"),
    ("smtp.google.com", "Google Workspace"),
    ("gmail-smtp-in.l.google.com", "Google"),
    ("mx.zoho.eu", "Zoho"),
    ("us-smtp-inbound-1.mimecast.com", "Mimecast"),
    ("mx.pphosted.com", "Proofpoint"),
    (MS_MX+".example.net", "Other"),
    ("fakemail.protection.outlook.com", "Other"),
])
def test_provider_suffix(host, expected):
    assert smtp.detect_provider(host) == expected


def test_exchange_directory_controls(monkeypatch):
    result, _ = run_session(monkeypatch, [OK, DBEB, DBEB], mx=MS_MX)
    assert result.outcome == smtp.SmtpOutcome.VALID
    assert result.diagnostics["provider"] == "Microsoft 365"
    assert [r["enhanced"] for r in result.diagnostics["replies"][-2:]] == ["5.4.1"] * 2
    assert "timestamp" not in str(result)
    assert "person@" not in str(result)


@pytest.mark.parametrize("host,replies,outcome", [
    (MS_MX, [DBEB], "invalid"),
    (MS_MX, [OK, BLOCKED], "unknown"),
    (MS_MX, [OK, (550, b"5.4.1 Access denied")], "unknown"),
    ("mx.other.test", [OK, DBEB], "unknown"),
    ("mx.other.test", [DBEB], "blocked"),
    (MS_MX, [(452, b"4.5.3 Too many recipients")], "temp_failure"),
    (MS_MX, [(252, b"cannot verify")], "unknown"),
])
def test_provider_boundaries(monkeypatch, host, replies, outcome):
    result, _ = run_session(monkeypatch, replies, mx=host)
    assert result.outcome.value == outcome


@pytest.mark.parametrize("name", ["it", "support", "123456", "abcdefgh123456", "xzzzzzz"])
def test_mailbox_independent_of_username(name):
    from validators.score_calculator import determine_status, determine_sub_status
    from validators.syntax_validator import is_role_based
    facts = (True, True, True, True, False, False)
    role = is_role_based(name + "@example.org")
    score, _ = calculate_score(*facts, username=name, role_based=role,
                               spf_valid=False, dmarc_valid=False, smtp_outcome="valid")
    assert score == 100
    assert determine_status(*facts, score).value == "deliverable"
    assert determine_sub_status(*facts, score, smtp_outcome="valid", role_based=role) == "mailbox_confirmed"
