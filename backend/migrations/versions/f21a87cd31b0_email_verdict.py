"""Allow terminal errors and index the displayed verdict and job activity."""
from alembic import op
import sqlalchemy as sa

revision = "f21a87cd31b0"
down_revision = "e90c4a12bf07"
branch_labels = None
depends_on = None

EXPR = """CASE
 WHEN status = 'processing' THEN 'processing'
 WHEN status = 'error' THEN 'error'
 WHEN disposable IS TRUE THEN 'unsafe'
 WHEN status IN ('verified','deliverable','trusted','probably_valid') THEN
   CASE WHEN role_based IS TRUE OR catch_all IS TRUE THEN 'risky' ELSE 'safe' END
 WHEN status IN ('risky','unconfirmed','uncertain') THEN 'risky'
 ELSE 'unsafe' END"""
INDEXES = {
    "ix_emails_verdict_created": "verdict, created_at",
    "ix_emails_job_updated": "job_id, updated_at",
    "ix_emails_verdict_reason": "verdict, reason_code, smtp_outcome",
}


def upgrade():
    bind = op.get_bind()
    cols = {col["name"]: col for col in sa.inspect(bind).get_columns("emails")}
    if bind.dialect.name != "mysql":
        op.add_column("emails", sa.Column("verdict", sa.String(10), sa.Computed(EXPR, persisted=False)))
        for name, fields in INDEXES.items():
            op.create_index(name, "emails", fields.split(", "))
        return
    # Fail quickly instead of queueing behind a busy metadata lock.
    op.execute("SET SESSION lock_wait_timeout = 8")
    status = cols["status"]
    if "error" not in status["type"].enums:
        values = [*status["type"].enums, "error"]
        sql_type = sa.Enum(*values).compile(dialect=bind.dialect)
        default = status["default"]
        if default not in (None, "processing", "'processing'"):
            raise RuntimeError("Unexpected email status default")
        default_sql = " DEFAULT 'processing'" if default else ""
        op.execute(f"ALTER TABLE emails MODIFY status {sql_type} NOT NULL{default_sql}, ALGORITHM=INPLACE, LOCK=NONE")
    if "verdict" not in cols:
        op.execute(f"ALTER TABLE emails ADD COLUMN verdict VARCHAR(10) AS ({EXPR}) VIRTUAL, ALGORITHM=INPLACE, LOCK=NONE")
    existing = {idx["name"] for idx in sa.inspect(bind).get_indexes("emails")}
    missing = [f"ADD INDEX {name} ({fields})" for name, fields in INDEXES.items() if name not in existing]
    if missing:
        op.execute("ALTER TABLE emails " + ", ".join(missing) + ", ALGORITHM=INPLACE, LOCK=NONE")


def downgrade():
    for name in INDEXES:
        op.drop_index(name, table_name="emails")
    op.drop_column("emails", "verdict")
    # Retain the enum extension so saved error records remain readable.
