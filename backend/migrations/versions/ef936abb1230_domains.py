"""Cover organization domain reports with indexed verdicts."""
import sqlalchemy as sa
from alembic import op

revision = "ef936abb1230"
down_revision = "ef275ae8d921"
branch_labels = depends_on = None

NAME = "ix_email_org_domain_summary"
COLUMNS = ["organization_id", "domain", "verdict", "created_at",
           "verified_at", "disposable", "role_based", "catch_all"]


def upgrade():
    if not op.get_context().as_sql:
        bind = op.get_bind()
        if bind.dialect.name == "mysql":
            op.execute("SET SESSION lock_wait_timeout = 8")
        for index in sa.inspect(bind).get_indexes("emails"):
            if index["name"] == NAME:
                if index["column_names"] != COLUMNS:
                    raise RuntimeError("Unexpected domain summary index definition")
                return
    op.create_index(NAME, "emails", COLUMNS)


def downgrade():
    op.drop_index(NAME, table_name="emails")
