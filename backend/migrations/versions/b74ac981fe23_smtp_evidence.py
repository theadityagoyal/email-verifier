"""Store sanitized SMTP evidence and separate inconclusive verdicts."""
from alembic import op
import sqlalchemy as sa

revision = "b74ac981fe23"
down_revision = "a6f2e8b41101"
branch_labels = depends_on = None

OLD = """CASE
 WHEN status = 'processing' THEN 'processing'
 WHEN status = 'error' THEN 'error'
 WHEN disposable IS TRUE THEN 'unsafe'
 WHEN status IN ('verified','deliverable','trusted','probably_valid') THEN
   CASE WHEN role_based IS TRUE OR catch_all IS TRUE THEN 'risky' ELSE 'safe' END
 WHEN status IN ('risky','unconfirmed','uncertain') THEN 'risky'
 ELSE 'unsafe' END"""
NEW = """CASE
 WHEN status = 'processing' THEN 'processing'
 WHEN status = 'error' THEN 'error'
 WHEN disposable IS TRUE THEN 'unsafe'
 WHEN status IN ('verified','deliverable','trusted','probably_valid') THEN
   CASE WHEN catch_all IS TRUE THEN 'risky' ELSE 'safe' END
 WHEN status = 'uncertain' THEN 'unknown'
 WHEN status IN ('risky','unconfirmed') THEN 'risky'
 ELSE 'unsafe' END"""
INDEXES = {
    "ix_emails_verdict_created": ["verdict", "created_at"],
    "ix_emails_verdict_reason": ["verdict", "reason_code", "smtp_outcome"],
}


def change(expression, upgrade):
    if op.get_bind().dialect.name == "mysql":
        op.execute("SET SESSION lock_wait_timeout = 8")
        # One DDL statement so a failure cannot leave filters without their indexes.
        clauses = [f"DROP INDEX {key}" for key in INDEXES]
        clauses.extend(["DROP COLUMN verdict",
                        "ADD COLUMN smtp_diagnostics JSON NULL" if upgrade else "DROP COLUMN smtp_diagnostics",
                        f"ADD COLUMN verdict VARCHAR(10) AS ({expression}) VIRTUAL"])
        clauses.extend(f"ADD INDEX {key} ({', '.join(cols)})" for key, cols in INDEXES.items())
        op.execute("ALTER TABLE emails " + ", ".join(clauses))
        return
    for key in INDEXES:
        op.drop_index(key, table_name="emails")
    op.drop_column("emails", "verdict")
    if upgrade:
        op.add_column("emails", sa.Column("smtp_diagnostics", sa.JSON()))
    else:
        op.drop_column("emails", "smtp_diagnostics")
    op.add_column("emails", sa.Column("verdict", sa.String(10), sa.Computed(expression, persisted=False)))
    for key, cols in INDEXES.items():
        op.create_index(key, "emails", cols)


def upgrade():
    change(NEW, True)


def downgrade():
    change(OLD, False)
