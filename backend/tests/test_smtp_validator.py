"""Exercise SMTP decisions without contacting a mail server."""
from unittest.mock import MagicMock

import pytest

from validators import smtp_validator as smtp
from validators.score_calculator import calculate_score

OK = (250, b"2.1.5 OK")
MISSING = (550, b"5.1.1 No such user")
BLOCKED = (550, b"5.7.1 Policy denied")


def run_session(monkeypatch, replies, sender=OK):
    client = MagicMock()
    client.__enter__.return_value = client
    client.connect.return_value = (220, b"ready")
    client.helo.return_value = OK
    client.mail.return_value = sender
    client.rcpt.side_effect = replies
    monkeypatch.setattr(smtp.smtplib, "SMTP", lambda **kwargs: client)
    result = smtp.verify_smtp("person@example.test", ["mx.example.test"])
    assert client.rcpt.call_count == len(replies)
    return result, [call.args[0] for call in client.rcpt.call_args_list]


@pytest.mark.parametrize("first", [(OK, MISSING), (MISSING, OK)])
@pytest.mark.parametrize("second,outcome,score", [
    ((MISSING, MISSING), "valid", 100),
    ((OK, OK), "catch_all", 70),
    ((MISSING, OK), "evasion_suspected", 55),
    ((OK, BLOCKED), "unknown", 50),
    (((451, b"try later"),), "unknown", 50),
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
    ([(452, b"quota")], "mailbox_full"),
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
