"""Cover tenant-scoped lists, dashboard flags, job counts and retry claims."""
import sqlalchemy as sa
from alembic import op

revision = "ef275ae8d921"
down_revision = "d85e901fa731"
branch_labels = depends_on = None

INDEXES = (
    ("emails", "ix_email_org_recent", "organization_id verified_at id"),
    ("emails", "ix_email_org_flags", "organization_id status disposable role_based catch_all"),
    ("emails", "ix_email_org_job_verdict", "organization_id job_id verdict"),
    ("job_results", "ix_result_org_job_bucket", "organization_id job_id bucket id"),
    ("smtp_retry_queue", "ix_retry_org_job_state", "organization_id job_id status next_retry_at"),
    ("smtp_retry_queue", "ix_retry_org_due", "organization_id status next_retry_at id"),
)


def upgrade():
    # MySQL commits each DDL statement. Resume safely after a partial upgrade.
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    for table, name, columns in INDEXES:
        existing = {i["name"]: i["column_names"] for i in inspector.get_indexes(table)} if inspector else {}
        if name in existing:
            if existing[name] != columns.split():
                raise RuntimeError(f"Unexpected definition for {name}")
            continue
        op.create_index(name, table, columns.split())


def downgrade():
    for table, name, _ in reversed(INDEXES):
        op.drop_index(name, table_name=table)
