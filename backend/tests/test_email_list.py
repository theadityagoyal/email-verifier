from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from api.v1.endpoints.dashboard import _summarize_emails, _email_query, email_rows


def test_rate_limit_filter_and_counts_distinguish_other_temporary_failures():
    metrics = _summarize_emails([("unknown", "SMTP_RATE_LIMITED", 9),
                                 ("unknown", "SMTP_TIMEOUT", 2)])
    assert metrics["reasons"]["unknown"] == {"rate_limited": 9, "temp_failure": 2}
    for reason in ("rate_limited", "temp_failure"):
        query = _email_query(None, None, None, False, None, None, None, None, None, reason)
        sql = str(query.compile(compile_kwargs={"literal_binds": True}))
        assert ("SMTP_RATE_LIMITED" in sql) == (reason == "rate_limited")


def test_grouped_counts_keep_unclassified_separate():
    metrics = _summarize_emails([
        ("safe", "MAILBOX_CONFIRMED", 8),
        ("unknown", "SMTP_TIMEOUT", 2),
        ("unknown", "SMTP_BLOCKED", 3),
        ("unsafe", None, 4),
        ("error", "SMTP_TIMEOUT", 1),
        ("processing", None, 2),
    ])
    assert metrics["counts"] == dict(safe=8, risky=0, unknown=5, unsafe=4, error=1, processing=2)
    assert metrics["reasons"]["unknown"] == {"temp_failure": 5}
    assert not metrics["reasons"]["error"]


@pytest.mark.parametrize("flag, reason", [("bad", None), (None, "bad")])
def test_unknown_filters_do_not_return_all_addresses(flag, reason):
    with pytest.raises(HTTPException) as error:
        _email_query(None, None, None, False, None, None, None, None, flag, reason)
    assert error.value.status_code == 422


@pytest.mark.asyncio
async def test_rows_do_not_wait_for_count_queries():
    db = AsyncMock()
    db.scalars.return_value = Mock()
    db.scalars.return_value.all.return_value = []
    assert await email_rows(db=db, page=1, size=20, score_min=None, score_max=None) == []
    db.scalars.assert_awaited_once()
    db.execute.assert_not_called()


def test_legacy_inconclusive_result_is_not_rejection():
    from api.v1.endpoints.dashboard import _email_row
    row = dict(email="user@example.test", domain="example.test", status="uncertain",
               syntax_valid=True, verified_at=None, smtp_valid=False, smtp_outcome="evasion_suspected",
               reason_code="SMTP_REJECTED", sub_status="smtp_rejected")
    assert _email_row(row).reason_code == "MAILBOX_ACCEPTED_UNVERIFIED"
    assert _email_row(row).smtp_valid is None
    assert row["reason_code"] == "SMTP_REJECTED"
    row["smtp_outcome"] = "invalid"
    assert _email_row(row).reason_code == "SMTP_REJECTED"


@pytest.mark.asyncio
async def test_upload_filter_recovers_repeated_addresses_and_scopes_domains(monkeypatch):
    from types import SimpleNamespace
    from api.v1.endpoints import email_reports as d, domain_reports
    db = AsyncMock()
    db.scalar.return_value = SimpleNamespace(status=d.JobStatus.completed, s3_key="file",
                                             file_name="list.csv", created_at=None, total=1)
    def read_file(*_):
        db.close.assert_awaited_once()
        return {"a@example.test"}
    monkeypatch.setattr(d, "_upload_addresses", read_file)
    scope = await d._upload_scope("one", db)
    for stmt in (d._email_query(None, None, None, False, None, None, None, None, None, None, scope),
                 domain_reports._domain_aggregate_subquery(scope=scope)):
        sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        assert "job_id = 'one'" in sql and "a@example.test" in sql
    db.scalar.side_effect = [db.scalar.return_value, 1, None]
    linked = await d._upload_scope("complete", db)
    db.close.assert_awaited_once()
    assert "a@example.test" not in str(linked.compile(compile_kwargs={"literal_binds": True}))
    with pytest.raises(HTTPException) as error:
        await d._upload_scope("deleted", db)
    assert error.value.status_code == 404


@pytest.mark.parametrize("status", ["processing", "error", "uncertain"])
def test_no_stale_scores_for_unclassified_verifications(status):
    from api.v1.endpoints.dashboard import _email_row
    row = dict(email="test@example.org", status=status, score=97, verified_at=None,
               syntax_valid=True, domain="example.org")
    assert _email_row(row).score is None
    for bounds in ((76, 100), (0, None), (None, 45)):
        q = _email_query(None, None, None, False, *bounds, None, None, None, None)
        assert "emails.verdict IN ('safe', 'risky', 'unsafe')" in str(
            q.compile(compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_dashboard_counts_and_trends_include_uncertain():
    from api.v1.endpoints import dashboard
    db = AsyncMock()
    rows = Mock()
    db.execute.return_value = rows
    rows.all.return_value = [(dashboard.EmailStatus.uncertain, "unknown", 3, 0, 0, 0)]
    total, statuses, buckets, *_ = await dashboard._counts(db)
    assert total == sum(statuses.values()) == statuses["uncertain"] == buckets["unknown"] == 3
    rows.all.return_value = [(dashboard.EmailStatus.uncertain, "unknown", "recent", 3)]
    trend, *_ = await dashboard._compute_dashboard_trends(db)
    assert trend["uncertain"] == 3
