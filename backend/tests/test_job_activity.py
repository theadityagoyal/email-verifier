import asyncio
import pytest
from services import job_activity as activity


def test_worker_stage_and_cleanup(monkeypatch):
    now = [10]
    monkeypatch.setattr(activity, "monotonic", lambda: now[0])

    async def check():
        now[0] += 2
        activity.set_stage("DNS")
        now[0] += 3
        assert activity.running_checks("other") == []
        assert activity.running_checks("job") == [
            dict(email="a@example.test", stage="DNS", elapsed_seconds=5, stage_seconds=3)
        ]
        raise RuntimeError("timeout")

    @activity.track_verification
    def worker(email, job_id):
        asyncio.run(check())

    with pytest.raises(RuntimeError, match="timeout"):
        worker("a@example.test", job_id="job")
    assert activity.running_checks("job") == []


def test_activity_during_worker_run(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from types import SimpleNamespace
    from api.v1.endpoints import bulk
    from tasks import bulk_processor
    from services import email_service

    reached, release = Event(), Event()

    async def pause(*args, **kwargs):
        reached.set()
        assert await asyncio.to_thread(release.wait, 5)
        return False

    async def noop(*args, **kwargs):
        pass

    async def status(*args):
        return SimpleNamespace(status=bulk.JobStatus.processing, processed=0,
                               updated_at=None, started_at=None, created_at=None)

    monkeypatch.setattr(bulk, "get_job_status", status)
    monkeypatch.setattr(bulk_processor, "_run_with_retry", lambda *args: None)
    monkeypatch.setattr(email_service, "_persist_result", noop)
    # Keep this worker test independent of the external disposable-domain list.
    monkeypatch.setattr(email_service, "is_disposable", lambda domain: False)
    monkeypatch.setattr(email_service, "async_check_domain_exists", pause)
    monkeypatch.setattr(email_service, "validate_syntax", lambda e: (True, e, "example.test"))
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(bulk_processor.verify_single_email_sync, "a@example.test", "id", True)
        try:
            assert reached.wait(5)
            data = asyncio.run(bulk.job_activity("id", 0, "", None))
            assert data["results"] == []
            assert data["running"][0]["stage"] == "Checking DNS and mail records"
        finally:
            release.set()
        future.result()
    assert activity.running_checks("id") == []
