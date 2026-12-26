"""Durable suppressions, workspace events and manual plans."""
from alembic import op
import sqlalchemy as sa

revision = "fb271be54981"
down_revision = "ef936abb1230"
branch_labels = depends_on = None


def upgrade():
    op.create_table("suppressions",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("organization_id", sa.BigInteger, nullable=False, index=True),
        sa.Column("target", sa.String(255), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Index("uq_suppression", "organization_id", "target", unique=True))
    op.create_table("workspace_activity",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("organization_id", sa.BigInteger, nullable=False, index=True),
        sa.Column("actor", sa.String(255), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("detail", sa.String(512), nullable=False),
        sa.Column("units", sa.BigInteger, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Index("ix_activity_date", "organization_id", "created_at"))
    op.create_table("workspace_plans",
        sa.Column("organization_id", sa.BigInteger, primary_key=True, autoincrement=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("credits", sa.BigInteger),
        sa.Column("expires_at", sa.DateTime),
        sa.Column("active", sa.Boolean, nullable=False),
        sa.Column("recheck_days", sa.Integer),
        sa.Column("next_run", sa.DateTime),
        sa.Column("webhook", sa.Boolean, nullable=False),
        sa.Column("event_cursor", sa.BigInteger, nullable=False))
    op.execute("""INSERT INTO suppressions (organization_id,target,reason,created_at)
        SELECT e.organization_id,e.email,
          CASE MAX(CASE f.outcome WHEN 'complaint' THEN 3 WHEN 'trap_report' THEN 2 ELSE 1 END)
          WHEN 3 THEN 'complaint' WHEN 2 THEN 'trap_report' ELSE 'hard_bounce' END,
          MAX(f.recorded_at)
        FROM emails e JOIN delivery_feedback f ON e.id=f.email_id AND e.organization_id=f.organization_id
        WHERE f.outcome IN ('complaint','trap_report','hard_bounce')
        GROUP BY e.organization_id,e.email""")


def downgrade():
    op.drop_table("workspace_plans")
    op.drop_table("workspace_activity")
    op.drop_table("suppressions")
