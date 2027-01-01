"""Exercise SMTP decisions without contacting a mail server."""
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import AsyncMock, MagicMock
from weakref import WeakValueDictionary

import pytest

from validators import smtp_validator as smtp
from validators.score_calculator import calculate_score

OK = (250, b"2.1.5 OK")
MISSING = (550, b"5.1.1 No such user")
BLOCKED = (550, b"5.7.1 Policy denied")


@pytest.fixture(autouse=True)
def isolated_policy(monkeypatch):
    from validators import smtp_policy
    monkeypatch.setattr(smtp.settings, "SMTP_CHECKS_PAUSED", False)
    monkeypatch.setattr(smtp.settings, "SMTP_TTL_DAYS", 1)
    monkeypatch.setattr(smtp, "_controls", OrderedDict())
    monkeypatch.setattr(smtp, "_control_locks", WeakValueDictionary())
    monkeypatch.setattr(smtp_policy, "_budgets", {})
    monkeypatch.setattr(smtp, "_public_mx", lambda host: ["192.0.2.1"])


def run_session(monkeypatch, replies, sender=OK, mx="mx.example.test", email="person@example.test"):
    client = MagicMock()
    client.__enter__.return_value = client
    client.connect.return_value = (220, b"ready")
    client.helo.return_value = OK
    client.rset.return_value = OK
    client.mail.return_value = sender
    client.rcpt.side_effect = replies
    monkeypatch.setattr(smtp.smtplib, "SMTP", lambda **kwargs: client)
    result = smtp.verify_smtp(email, [mx])
    assert client.rcpt.call_count == len(replies)
    return result, [call.args[0] for call in client.rcpt.call_args_list]


GOOGLE = "gmail-smtp-in.l.google.com"
WORKSPACE = "aspmx.l.google.com"


@pytest.mark.parametrize("domain", ["gmail.com", "GOOGLEMAIL.com"])
@pytest.mark.parametrize("reply,outcome", [(OK, "valid"), (MISSING, "invalid"),
                                           (BLOCKED, "blocked"), ((450, b"4.2.1 busy"), "rate_limited")])
def test_consumer_gmail_skips_only_controls(monkeypatch, domain, reply, outcome):
    result, targets = run_session(monkeypatch, [reply], mx=GOOGLE, email=f"a@{domain}")
    assert result.outcome.value == outcome
    assert targets == [f"a@{domain.lower()}"] and not smtp._controls


def test_consumer_unexpected_route_cannot_confirm(monkeypatch):
    result, _ = run_session(monkeypatch, [OK], email="a@gmail.com")
    assert result.outcome == smtp.SmtpOutcome.UNKNOWN


@pytest.mark.parametrize("domain", ["team.example", "sub.gmail.com", "gmail.com.example"])
@pytest.mark.parametrize("control,outcome", [(MISSING, "valid"), (OK, "catch_all")])
def test_workspace_reuses_only_domain_evidence(monkeypatch, domain, control, outcome):
    first, _ = run_session(monkeypatch, [OK, control, control], mx=WORKSPACE, email=f"a@{domain}")
    again, addresses = run_session(monkeypatch, [OK], mx=WORKSPACE, email=f"b@{domain.upper()}")
    assert first.outcome.value == again.outcome.value == outcome
    assert first.catch_all_outcome == again.catch_all_outcome
    assert again.diagnostics["control_source"] == "domain_cache"
    assert addresses == [f"b@{domain}"]
    assert [r["stage"] for r in again.diagnostics["replies"]] == ["connect", "helo", "mail", "target"]
    missing, _ = run_session(monkeypatch, [MISSING], mx=WORKSPACE, email=f"c@{domain}")
    assert missing.outcome == smtp.SmtpOutcome.INVALID


def test_domain_ttl_is_fixed_and_mx_changes_reprobe(monkeypatch):
    now = [0.]
    monkeypatch.setattr(smtp, "monotonic", lambda: now[0])
    run_session(monkeypatch, [OK, MISSING, MISSING])
    now[0] += smtp._CONTROL_TTL_SECONDS - 1
    run_session(monkeypatch, [OK])
    now[0] += 1
    changed, _ = run_session(monkeypatch, [OK, OK, OK])
    assert changed.catch_all_outcome
    new_route, _ = run_session(monkeypatch, [OK, MISSING, MISSING], mx="new.mx.example")
    assert new_route.outcome == smtp.SmtpOutcome.VALID
    assert new_route.diagnostics["control_source"] == "live"


@pytest.mark.parametrize("controls", [[BLOCKED], [MISSING, (451, b"4.7.1 retry")], [TimeoutError()],
                                      [OK, MISSING, OK, MISSING], [MISSING, OK, MISSING, MISSING]])
def test_ambiguous_controls_never_seed_domain_cache(monkeypatch, controls):
    run_session(monkeypatch, [OK, *controls])
    assert not smtp._controls
    confirmed, _ = run_session(monkeypatch, [OK, MISSING, MISSING])
    assert confirmed.outcome == smtp.SmtpOutcome.VALID


def test_one_probe_pair_for_concurrent_targets(monkeypatch):
    gate = Barrier(8, timeout=5)
    def factory(**kwargs):
        client = MagicMock()
        client.connect.return_value = (220, b"ready")
        client.helo.return_value = client.mail.return_value = OK
        def rcpt(address):
            if client.rcpt.call_count == 1:
                gate.wait()
                return OK
            return MISSING
        client.rcpt.side_effect = rcpt
        return client
    monkeypatch.setattr(smtp.smtplib, "SMTP", factory)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda i: smtp._smtp_check(f"a{i}@example.test", WORKSPACE, 2), range(8)))
    assert all(r.outcome == smtp.SmtpOutcome.VALID for r in results)
    assert Counter(r.diagnostics["control_source"] for r in results) == {"live": 1, "domain_cache": 7}
    assert not smtp._control_locks


@pytest.mark.asyncio
async def test_force_fresh_and_scheduler_share_controls(monkeypatch):
    from models.tenant import organization_scope
    from services import bulk_dns, email_service as service
    from tasks import retry_scheduler
    from utils.timezone import utc_now_naive
    monkeypatch.setattr(service, "_persist_result", AsyncMock())
    monkeypatch.setattr(service, "is_disposable", lambda _: False)
    monkeypatch.setattr(service, "_lookup_dns", AsyncMock(return_value=bulk_dns.DnsRecords(
        True, (WORKSPACE,), True, True, utc_now_naive())))
    client = MagicMock()
    client.connect.return_value = (220, b"ready")
    client.helo.return_value = client.mail.return_value = OK
    client.rcpt.side_effect = [OK, MISSING, MISSING, OK, OK]
    monkeypatch.setattr(smtp.smtplib, "SMTP", lambda **kwargs: client)
    with organization_scope(1):
        for user in ("alice", "bob"):
            item = await service.verify_email(f"{user}@example.org", job_id="controls", force_fresh=True)
            assert item.result == "safe" and not item.smtp_reused
        retry = await retry_scheduler.async_verify_smtp("third@example.org", [WORKSPACE])
    assert client.rcpt.call_count == 5
    assert retry.diagnostics["control_source"] == "domain_cache"
    assert retry.outcome == smtp.SmtpOutcome.VALID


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
    assert [r["enhanced"] for r in result.diagnostics["replies"] if r["stage"].startswith("control_")] == ["5.4.1"] * 2
    assert "timestamp" not in str(result)
    assert "person@" not in str(result)


@pytest.mark.parametrize("host,replies,outcome", [
    (MS_MX, [DBEB], "invalid"),
    (MS_MX, [OK, BLOCKED], "unknown"),
    (MS_MX, [OK, (550, b"5.4.1 Access denied")], "unknown"),
    ("mx.other.test", [OK, DBEB], "unknown"),
    ("mx.other.test", [DBEB], "blocked"),
    (MS_MX, [(452, b"4.5.3 Too many recipients")], "recipient_limit"),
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


LIMIT = (452, b"4.5.3 Too many recipients")


def test_exchange_one_recipient_per_envelope(monkeypatch):
    result, _ = run_session(monkeypatch, [OK, DBEB, DBEB], mx=MS_MX)
    assert [r["stage"] for r in result.diagnostics["replies"]] == [
        "connect", "helo", "mail", "target", "reset", "mail", "control_a",
        "reset", "mail", "control_b",
    ]
    assert result.outcome == smtp.SmtpOutcome.VALID


@pytest.mark.parametrize("replies", [[OK, LIMIT], [OK, DBEB, LIMIT], [LIMIT]])
def test_recipient_limit_stops_checks(monkeypatch, replies):
    from validators.score_calculator import determine_sub_status, determine_status
    result, _ = run_session(monkeypatch, replies, mx=MS_MX)
    assert result.smtp_code == replies[0][0]
    assert result.outcome == smtp.SmtpOutcome.RECIPIENT_LIMIT
    assert result.diagnostics["reason"] == "recipient_limit"
    assert result.diagnostics["replies"][-1]["enhanced"] == "4.5.3"
    facts = (True, True, True, None, False, None)
    score, _ = calculate_score(*facts, smtp_outcome=result.outcome.value)
    assert score is None
    assert determine_status(*facts, score).value == "uncertain"
    assert determine_sub_status(*facts, score, smtp_outcome=result.outcome.value) == "smtp_recipient_limit"


@pytest.mark.parametrize("failed", ["reset", "mail"])
def test_control_envelope_failure_is_not_missing(monkeypatch, failed):
    client = MagicMock()
    client.__enter__.return_value = client
    client.connect.return_value = (220, b"ready")
    client.helo.return_value = OK
    client.mail.side_effect = [OK, MISSING]
    client.rset.return_value = MISSING if failed == "reset" else OK
    client.rcpt.return_value = OK
    monkeypatch.setattr(smtp.smtplib, "SMTP", lambda **kwargs: client)
    result = smtp.verify_smtp("person@example.test", [MS_MX])
    assert result.outcome == smtp.SmtpOutcome.UNKNOWN
    assert result.diagnostics["replies"][-1]["stage"] == failed
    client.rcpt.assert_called_once_with("person@example.test")
    client.data.assert_not_called()


@pytest.mark.parametrize("host,expected", [
    ("alt4.gmail-smtp-in.l.google.com", "Google"),
    ("outlook-com.olc.protection.outlook.com", "Outlook.com"),
    ("mta5.am0.yahoodns.net", "Yahoo"),
    ("mx-aol.mail.gm0.yahoodns.net", "Yahoo"),
    ("yahoo.mta.mail.yahoo.com", "Yahoo"),
    ("MX01.mail.icloud.com.", "iCloud"),
    ("mail.protonmail.ch", "Proton Mail"),
    ("mailsec.protonmail.ch", "Proton Mail"),
    ("inbound-smtp.us-west-2.amazonaws.com", "Amazon SES"),
    ("inbound-smtp.ap-southeast-1.amazonaws.com", "Amazon SES"),
    ("feedback-smtp.us-west-2.amazonses.com", "Other"),
    ("smtp.secureserver.net", "GoDaddy"),
    ("mailstore1.secureserver.net", "GoDaddy"),
    ("mx2.zoho.in", "Zoho"), ("smtpin3.zoho.com", "Zoho"),
    ("mx1-us1.ppe-hosted.com", "Proofpoint"),
    ("mx01.mail.icloud.com.example.org", "Other"),
    ("inbound-smtp.us-east-1.amazonaws.com.example.org", "Other"),
    ("notzoho.com", "Other"), ("blog.zoho.com", "Other"),
    ("fakeyahoodns.net", "Other"), ("unknown.secureserver.net", "Other"),
])
def test_provider_routes(host, expected):
    assert smtp.detect_provider(host) == expected


@pytest.mark.parametrize("mx,code,text,outcome", [
    ("smtp.google.com", 550, "5.2.1 The email account is inactive", "mailbox_disabled"),
    ("gmail-smtp-in.l.google.com", 550, "5.2.1 Receiving mail at a rate exceeding limits", "rate_limited"),
    ("smtp.google.com", 550, "5.2.1 Unspecified problem", "unknown"),
    ("smtp.google.com", 421, "4.7.28 unusual sending rate", "rate_limited"),
    ("smtp.google.com", 451, "4.7.26 DMARC check failed", "blocked"),
    ("smtp.google.com", 450, "4.2.1 Too fast", "rate_limited"),
    ("smtp.google.com", 452, "4.2.2 storage", "mailbox_full"),
    ("mx.zoho.eu", 550, "5.1.1 User unknown", "invalid"),
    ("mx.zoho.eu", 553, "Relaying disallowed", "blocked"),
    ("mx.zoho.eu", 550, "user unknown", "unknown"),
    ("mta5.am0.yahoodns.net", 554, "This user doesn't have a yahoo.com account", "invalid"),
    ("mta5.am0.yahoodns.net", 554, "Transaction failed", "unknown"),
    ("mta5.am0.yahoodns.net", 451, "deferred", "temp_failure"),
    ("mta5.am0.yahoodns.net", 421, "4.7.0 [TSS04] deferred", "rate_limited"),
    ("mta5.am0.yahoodns.net", 554, "5.7.1 User unknown", "blocked"),
    ("mx01.mail.icloud.com", 550, "5.1.1 unknown recipient", "invalid"),
    ("mx01.mail.icloud.com", 550, "5.7.1 policy", "blocked"),
    ("mail.protonmail.ch", 550, "5.2.1 Account disabled", "mailbox_disabled"),
    ("mail.protonmail.ch", 552, "5.2.2 no space", "mailbox_full"),
    ("smtp.secureserver.net", 550, "#5.7.1 Sender address rejected", "blocked"),
    ("smtp.secureserver.net", 550, "5.1.1 Bad destination", "invalid"),
    ("eu.mimecast.com", 451, "Internal resources are temporarily unavailable", "greylisted"),
    ("eu.mimecast.com", 451, "Unable to process connection", "temp_failure"),
    ("eu.mimecast.com", 550, "SPF Sender Invalid", "blocked"),
    ("eu.mimecast.com", 550, "Invalid Recipient.", "invalid"),
    ("mx.pphosted.com", 550, "5.7.1 IP listed", "blocked"),
    ("mx.pphosted.com", 550, "user unknown", "unknown"),
    ("mx.example.org", 550, "Quoted 5.1.1 from a relay", "unknown"),
    ("mx.example.org", 550, "5.1.1 sender address rejected", "blocked"),
    ("mx.example.org", 554, "This user doesn't have a yahoo.com account", "unknown"),
    ("outlook-com.olc.protection.outlook.com", 550, DBEB[1].decode(), "blocked"),
])
def test_provider_reply(monkeypatch, mx, code, text, outcome):
    result, _ = run_session(monkeypatch, [(code, text.encode())], mx=mx)
    assert result.outcome.value == outcome
    assert result.diagnostics["replies"][-1]["signal"] == outcome
    assert text not in result.raw_response


@pytest.mark.parametrize("mx", ["mx.pphosted.com", "us.mimecast.com", "inbound-smtp.us-west-2.amazonaws.com"])
def test_gateway_is_not_a_mailbox(monkeypatch, mx):
    from validators.score_calculator import determine_sub_status, determine_status
    result, _ = run_session(monkeypatch, [OK], mx=mx)
    assert result.outcome == smtp.SmtpOutcome.GATEWAY_ACCEPTED
    assert result.diagnostics["gateway"]
    facts = (True, True, True, None, False, None)
    score, _ = calculate_score(*facts, smtp_outcome=result.outcome.value)
    assert score is None
    assert determine_status(*facts, score).value == "uncertain"
    assert determine_sub_status(*facts, score, smtp_outcome=result.outcome.value) == "smtp_gateway_accepted"


def test_control_policy_and_sender_stage_never_prove_mailbox(monkeypatch):
    mx = "mx.zoho.in"
    result, _ = run_session(monkeypatch, [OK, MISSING, BLOCKED], mx=mx)
    assert result.outcome == smtp.SmtpOutcome.UNKNOWN
    assert result.diagnostics["replies"][-1]["signal"] == "blocked"
    result, _ = run_session(monkeypatch, [], sender=BLOCKED, mx=mx)
    assert result.outcome == smtp.SmtpOutcome.BLOCKED
    result, _ = run_session(monkeypatch, [], sender=MISSING, mx=mx)
    assert result.outcome == smtp.SmtpOutcome.UNKNOWN


@pytest.mark.parametrize("host,message,expected", [
    ("outlook-com.olc.protection.outlook.com", "5.5.0 Requested action not taken: mailbox unavailable (S2017062302) [mx]", "invalid"),
    ("hotmail-com.olc.protection.outlook.com", "5.5.0 Requested action not taken: mailbox unavailable", "invalid"),
    ("outlook-com.olc.protection.outlook.com", "5.5.0 Requested action not taken: mailbox unavailable due to policy", "blocked"),
    ("outlook-com.olc.protection.outlook.com", "5.5.0", "unknown"),
    (MS_MX, "5.5.0 Requested action not taken: mailbox unavailable", "unknown"),
])
def test_consumer_outlook_only(monkeypatch, host, message, expected):
    result, _ = run_session(monkeypatch, [(550, message.encode())], mx=host)
    assert result.outcome.value == expected


def test_quit_error_preserves_policy_reply(monkeypatch):
    client = MagicMock()
    client.connect.return_value = (220, b"ready")
    client.helo.return_value = client.mail.return_value = OK
    client.rcpt.return_value = BLOCKED
    client.quit.side_effect = smtp.smtplib.SMTPResponseException(421, b"closing")
    monkeypatch.setattr(smtp.smtplib, "SMTP", lambda **kw: client)
    result = smtp.verify_smtp("qa@icloud.com", ["mx01.mail.icloud.com", "mx02.mail.icloud.com"])
    assert result.outcome.value == "blocked" and result.smtp_code == 550
    client.quit.assert_called_once()
    client.close.assert_called_once()
    client.rcpt.assert_called_once()


@pytest.mark.parametrize("error,reason", [
    (ConnectionRefusedError, "connection_refused"), (TimeoutError, "timeout"),
    (smtp.socket.gaierror, "mx_resolution_failed"),
    (smtp.smtplib.SMTPServerDisconnected, "disconnected"),
])
def test_no_reply_diagnostics(monkeypatch, error, reason):
    client = MagicMock()
    client.connect.side_effect = error("private@address.example")
    monkeypatch.setattr(smtp.smtplib, "SMTP", lambda **kw: client)
    monkeypatch.setattr(smtp, "SMTP_RETRIES", 1)
    monkeypatch.setattr(smtp.settings, "SMTP_RETRY_ENABLED", False)
    result = smtp.verify_smtp("qa@proton.me", ["mail.protonmail.ch"])
    trace = result.diagnostics
    assert trace["reason"] == reason and trace["stage"] == "connect"
    assert len(trace["attempts"]) == 2 and trace["replies"] == []
    assert "private" not in str(trace)


def test_idn_control_disconnect_keeps_target(monkeypatch):
    client = MagicMock()
    client.connect.return_value = (220, b"ready")
    client.helo.return_value = client.mail.return_value = OK
    client.rcpt.side_effect = [OK, ConnectionResetError()]
    monkeypatch.setattr(smtp.smtplib, "SMTP", lambda **kw: client)
    result = smtp.verify_smtp("qa@b\u00fccher.example.net", ["mx.example.net"])
    assert result.smtp_code == 250 and result.outcome.value == "unknown"
    assert result.diagnostics["stage"] == "control_a"
    assert result.diagnostics["reason"] == "disconnected"
    assert all(c.args[0].endswith("@xn--bcher-kva.example.net") for c in client.rcpt.call_args_list)
    client.data.assert_not_called()


def test_spamhaus_pauses_before_next_connection(monkeypatch):
    reply = (550, b"5.7.1 Client host [192.0.2.1] blocked using Spamhaus private@sample.org")
    result, _ = run_session(monkeypatch, [reply], mx=MS_MX)
    assert result.diagnostics["policy_detail"] == "spamhaus"
    assert "private" not in str(result) and "192.0.2" not in str(result)
    monkeypatch.setattr(smtp, "_smtp_check", lambda *args: pytest.fail("paused"))
    paused = smtp.verify_smtp("qa@example.org", [MS_MX, "other.example.net"])
    assert paused.diagnostics["reason"] == "provider_paused"
    assert paused.smtp_code == 0 and paused.diagnostics["replies"] == []


def test_policy_block_on_control_does_not_confirm_recipient(monkeypatch):
    result, _ = run_session(monkeypatch, [OK, (550, b"5.7.1 blocked using Spamhaus")], mx=MS_MX)
    assert result.outcome.value == "unknown"
    assert result.diagnostics["policy_detail"] == "spamhaus"
    assert result.diagnostics["remaining_seconds"] > 0
