import asyncio
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select

from api.v1.endpoints import dashboard, verify
from models.models import Email
from models.tenant import organization_scope
from services import dashboard_cache as cache
from tasks import retry_scheduler as scheduler


def test_recent_index_order_preserves_nulls_last():
    def sql(direction):
        return str(select(Email.id).order_by(*dashboard._email_order("verified_at", direction)))
    assert "ORDER BY emails.verified_at DESC, emails.id DESC" in sql("desc")
    assert "verified_at IS NULL ASC" in sql("asc")


@pytest.mark.asyncio
async def test_notifications_only_invalidate_their_own_cache():
    calls = []

    @cache.cached_read()
    async def overview(db):
        calls.append("overview")

    @cache.cached_read(scope="notifications")
    async def notifications(db):
        calls.append("notifications")

    with organization_scope(87):
        session = SimpleNamespace(info={})
        await overview(db=session)
        await notifications(db=session)
        cache._mark_change(session, "notifications")
        cache._invalidate(session)
        await overview(db=session)
        await notifications(db=session)
        assert calls == ["overview", "notifications", "notifications"]


@pytest.mark.asyncio
async def test_reduced_lane_is_shared_across_workspaces(monkeypatch):
    now = [100.]
    monkeypatch.setattr(scheduler, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(scheduler, "_recovery_after", {})
    monkeypatch.setattr(scheduler, "_last_lane", {})
    budget = SimpleNamespace(pause_seconds=lambda: 0, reduced=lambda: True, recovery_interval=lambda: 30,
                             recovery_wait=lambda: 0)
    monkeypatch.setattr(scheduler, "budget_for", lambda host: budget)
    db = AsyncMock()
    db.execute.return_value = Mock(all=lambda: [("smtp.google.com", 0)])
    db.scalars.return_value = Mock(all=lambda: ["row"])
    with organization_scope(10):
        assert await scheduler._fetch_due_retries(db, 4) == ["row"]
    with organization_scope(11):
        now[0] += 10
        assert await scheduler._fetch_due_retries(db, 4) == []
        now[0] += 20
        assert await scheduler._fetch_due_retries(db, 4) == ["row"]
    assert db.scalars.await_count == 2


@pytest.mark.asyncio
async def test_timeout_keeps_original_verification_alive(monkeypatch):
    real_timeout = asyncio.timeout
    finished = asyncio.Event()

    async def slow(*args, **kwargs):
        await asyncio.sleep(0)
        finished.set()

    monkeypatch.setattr(verify, "verify_email", slow)
    monkeypatch.setattr(verify.asyncio, "timeout", lambda _: real_timeout(0))
    with pytest.raises(verify.HTTPException) as exc:
        await verify.verify_email_endpoint(SimpleNamespace(email="qa@example.org", force_fresh=True))
    assert exc.value.status_code == 504
    await asyncio.wait_for(finished.wait(), 1)
    await asyncio.sleep(0)
    assert not verify._active_checks


def test_read_indexes_match_models_and_resume(monkeypatch):
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from models.models import Base
    migration = import_module("migrations.versions.ef275ae8d921_read_indexes")
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        metadata = sa.MetaData()
        for table, name, columns in migration.INDEXES:
            index = next(i for i in Base.metadata.tables[table].indexes if i.name == name)
            assert list(index.columns.keys()) == columns.split()
            target = sa.Table(table, metadata, extend_existing=True)
            for column in columns.split():
                if column not in target.c:
                    target.append_column(sa.Column(column, sa.Integer))
        metadata.create_all(conn)
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(conn)))
        migration.upgrade()
        migration.upgrade()
        for table, name, columns in migration.INDEXES:
            assert name in {i["name"] for i in sa.inspect(conn).get_indexes(table)}
        migration.downgrade()
        assert all(not sa.inspect(conn).get_indexes(table) for table in metadata.tables)


def test_release_keeps_remaining_provider_pauses(tmp_path, monkeypatch):
    from validators import smtp_policy as policy
    monkeypatch.setattr(policy, "_budgets", {})
    monkeypatch.setattr(policy, "time", lambda: 5000)
    monkeypatch.setattr(policy, "monotonic", lambda: 100)
    google = policy.budget_for("smtp.google.com")
    google.rate_until, google.penalty, google.successes = 400, 2, 3
    microsoft = policy.budget_for("mail.protection.outlook.com")
    microsoft.observe_block("spamhaus")
    policy.save_cooldowns(tmp_path)
    monkeypatch.setattr(policy, "_budgets", {})
    monkeypatch.setattr(policy, "time", lambda: 5100)
    monkeypatch.setattr(policy, "monotonic", lambda: 10)
    policy.restore_cooldowns(tmp_path)
    google = policy.budget_for("smtp.google.com")
    assert google.pause_seconds() == 200
    assert (google.penalty, google.successes) == (2, 3)
    microsoft = policy.budget_for("mail.protection.outlook.com")
    assert microsoft.pause_seconds() == max(0, policy.settings.SMTP_POLICY_COOLDOWN - 100)
