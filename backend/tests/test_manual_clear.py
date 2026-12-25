from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from api.v1.endpoints.delivery import Report, report_delivery
from utils.timezone import utc_now_naive
from models.models import DeliveryFeedback
from services import delivery_history as history
from tasks.ses_feedback import record


@pytest.mark.asyncio
@pytest.mark.parametrize("stamp", ["12:00:00Z", "12:00:00+00:00", "17:30:00+05:30"])
async def test_delivery_compares_utc_instants(stamp):
    from fastapi import HTTPException
    row = NS(id=8, verified_at=datetime(2026, 1, 1, 12), status=NS(value="verified"),
             smtp_outcome=None, smtp_diagnostics={}, mx_found=False, verdict="safe")
    db = NS(scalar=AsyncMock(side_effect=[row, None, row]), add=Mock(), commit=AsyncMock())
    report = Report(email="a@example.org", verified_at="2026-01-01T" + stamp, outcome="delivered")
    assert await report_delivery(report, db) == {"outcome": "delivered"}
    row.verified_at = datetime(2026, 1, 1, 12, 0, 1)
    with pytest.raises(HTTPException) as exc:
        await report_delivery(report, db)
    assert exc.value.status_code == 409
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", [True, False])
async def test_clear_is_durable_and_correctable(existing):
    now = utc_now_naive()
    row = NS(id=8, email="a@example.org", verified_at=now, smtp_checked_at=now,
             smtp_outcome="valid", smtp_diagnostics={}, mx_found=False,
             status=NS(value="verified"), verdict="safe")
    previous = DeliveryFeedback(email_id=row.id, checked_at=now, source_time=now,
                                outcome="delivered") if existing else None
    db = NS(scalar=AsyncMock(side_effect=[row, previous]), add=Mock(), commit=AsyncMock())
    report = Report(email=row.email, verified_at=now, outcome="clear")
    await report_delivery(report, db)
    marker = previous if existing else db.add.call_args.args[0]
    assert marker.outcome == "clear" and marker.source_time is None
    assert marker.email_id == row.id and marker.checked_at == now
    for outcome in ("delivered", "hard_bounce", "complaint"):
        session = Mock()
        session.scalar.side_effect = [row, marker]
        assert not record(session, row.email, now, now, outcome)
        session.add.assert_not_called()
    db.scalar.side_effect = [row, marker]
    report.outcome = "delivered"
    await report_delivery(report, db)
    assert marker.outcome == "delivered" and marker.source_time is None


@pytest.mark.asyncio
async def test_clear_excluded_from_queries(monkeypatch):
    db = NS(execute=AsyncMock(return_value=[]))
    monkeypatch.setattr(history, "assess", lambda *args: None)
    row = NS(id=5, domain="example.org", mx_found=False, smtp_diagnostics={})
    await history.enrich_rows(db, [row], [NS()])
    await history.provider_metrics(db)
    recent, stats, metrics = [str(c.args[0].compile(compile_kwargs={"literal_binds": True}))
                              for c in db.execute.await_args_list]
    for statement in (recent, metrics):
        assert "delivery_feedback.outcome != 'clear'" in statement
    assert "delivery_feedback.outcome IN ('delivered', 'hard_bounce')" in stats
