"""Include verification age in the existing domain covering index."""
from alembic import op
from sqlalchemy import inspect

revision = "e90c4a12bf07"
down_revision = "d49bd1285fa0"
branch_labels = None
depends_on = None

NAME = "ix_emails_domain_summary"
BASE = ["domain","created_at","status","disposable","role_based","catch_all"]


def replace(columns):
    bind = op.get_bind()
    current = next((i for i in inspect(bind).get_indexes("emails") if i["name"] == NAME), None)
    if current and current["column_names"] == columns:
        return
    if current and bind.dialect.name == 'mysql':
        op.execute(f"ALTER TABLE emails DROP INDEX {NAME}, ADD INDEX {NAME} ({', '.join(columns)}), ALGORITHM=INPLACE, LOCK=NONE")
    else:
        if current:
            op.drop_index(NAME, table_name="emails")
        op.create_index(NAME, "emails", columns)


def upgrade():
    replace(BASE + ["verified_at"])


def downgrade():
    replace(BASE)
