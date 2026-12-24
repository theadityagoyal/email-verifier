"""Index list filters and the default newest-first order."""

from alembic import op
from sqlalchemy import inspect

revision = "c381e4b26a70"
down_revision = "a9c4d7e2f5b1"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_emails_created_at": ["created_at"],
    "ix_emails_score": ["score"],
    "ix_emails_reason_code": ["reason_code"],
    "ix_emails_domain_created_at": ["domain", "created_at"],
}


def upgrade():
    bind = op.get_bind()
    existing = {idx["name"] for idx in inspect(bind).get_indexes("emails")}
    missing = {key: cols for key, cols in INDEXES.items() if key not in existing}
    if not missing:
        return
    if bind.dialect.name == "mysql":
        # Request an online index build. Fail instead of blocking writers.
        additions = [f"ADD INDEX {name} ({', '.join(cols)})" for name, cols in missing.items()]
        op.execute("ALTER TABLE emails " + ", ".join(additions) + ", ALGORITHM=INPLACE, LOCK=NONE")
    else:
        for name, cols in missing.items():
            op.create_index(name, "emails", cols)


def downgrade():
    for name in reversed(INDEXES):
        op.drop_index(name, table_name="emails")
