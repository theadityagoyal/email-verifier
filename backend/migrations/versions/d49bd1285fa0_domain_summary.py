"""Cover domain grouping and classification without reading full email rows."""

from alembic import op
from sqlalchemy import inspect

revision = "d49bd1285fa0"
down_revision = "c381e4b26a70"
branch_labels = None
depends_on = None

NAME = "ix_emails_domain_summary"
COLUMNS = ["domain", "created_at", "status", "disposable", "role_based", "catch_all"]


def upgrade():
    bind = op.get_bind()
    if any(idx["name"] == NAME for idx in inspect(bind).get_indexes("emails")):
        return
    if bind.dialect.name == "mysql":
        op.execute(f"ALTER TABLE emails ADD INDEX {NAME} ({', '.join(COLUMNS)}), ALGORITHM=INPLACE, LOCK=NONE")
    else:
        op.create_index(NAME, "emails", COLUMNS)


def downgrade():
    op.drop_index(NAME, table_name="emails")
