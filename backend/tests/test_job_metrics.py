from types import SimpleNamespace
import pytest
from models.models import EmailStatus
from utils.job_metrics import cache_hit_rate, progress_percent, check_reuse


@pytest.mark.parametrize("dns,smtp,reused_dns,reused_smtp,status,expected", [
    (True, True, True, True, EmailStatus.verified, (1,1,1)),
    (True, True, True, False, EmailStatus.risky, (0,1,0)),
    (True, False, True, False, EmailStatus.invalid, (1,1,0)),
    (False, False, False, False, EmailStatus.invalid, (0,0,0)),
    (True, True, True, True, EmailStatus.error, (0,1,1)),
    (True, True, False, False, EmailStatus.verified, (0,0,0)),
])
def test_reuse(dns,smtp,reused_dns,reused_smtp,status,expected):
    result = SimpleNamespace(record_existed=True, status=status, dns_check_applicable=dns,
        smtp_check_applicable=smtp, dns_reused=reused_dns, smtp_reused=reused_smtp)
    assert check_reuse(result) == expected


def test_progress_and_reuse_have_different_denominators():
    assert progress_percent(8,100) == 8
    assert cache_hit_rate(6,8) == 75
    assert cache_hit_rate(1,16) == 6.3
    assert progress_percent(999,1000) == 99
    assert cache_hit_rate(0,0) == progress_percent(0,0) == 0


@pytest.mark.asyncio
async def test_poll_reads_only_new_checkpoints_and_isolates_workspaces(monkeypatch):
    from collections import OrderedDict
    from unittest.mock import AsyncMock, Mock
    from models.tenant import organization_scope
    from services import job_counts

    monkeypatch.setattr(job_counts, "_checkpoints", OrderedDict())
    db = AsyncMock()
    cursor = Mock()
    db.execute.return_value = cursor
    job = SimpleNamespace(job_id="batch", processed=2)
    with organization_scope(1):
        cursor.all.return_value = [("batch", "safe", 1, 5), ("batch", "error", 1, 8)]
        counts = await job_counts.job_bucket_counts(db, [job])
        assert counts["batch"] == {"safe": 1, "error": 1}
        assert await job_counts.job_bucket_counts(db, [job]) == counts
        db.execute.assert_awaited_once()
        job.processed = 4
        cursor.all.return_value = [("batch", "safe", 1, 15), ("batch", "unknown", 1, 17)]
        counts = await job_counts.job_bucket_counts(db, [job])
        assert counts["batch"] == {"safe": 2, "unknown": 1, "error": 1}
        sql = db.execute.await_args.args[0].compile(compile_kwargs={"literal_binds": True})
        assert "job_results.id > 8" in str(sql)
    with organization_scope(2):
        cursor.all.return_value = [("batch", "unsafe", 4, 20)]
        assert await job_counts.job_bucket_counts(db, [job]) == {"batch": {"unsafe": 4}}
    with organization_scope(1):
        assert await job_counts.job_bucket_counts(db, [job]) == counts
    assert db.execute.await_count == 3


@pytest.mark.asyncio
async def test_legacy_job_results_are_not_cached():
    from unittest.mock import AsyncMock, Mock
    from services.job_counts import job_bucket_counts
    db = AsyncMock()
    cursor = Mock()
    db.execute.return_value = cursor
    cursor.all.side_effect = [[], [("old", "safe", 3)], [], [("old", "unknown", 3)]]
    job = SimpleNamespace(job_id="old", processed=3)
    assert await job_bucket_counts(db, [job]) == {"old": {"safe": 3}}
    assert await job_bucket_counts(db, [job]) == {"old": {"unknown": 3}}
