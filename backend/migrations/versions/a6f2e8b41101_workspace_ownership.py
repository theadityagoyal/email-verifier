"""Attach historical records to the installed workspace before enabling signup."""
import json
import os
import sqlalchemy as sa
from alembic import op
from accounts import DEFAULT_FILE
from models.identity import directory, organizations, users

revision = "a6f2e8b41101"
down_revision = "f21a87cd31b0"
branch_labels = depends_on = None
tables = ("jobs", "notifications", "api_keys", "api_key_usage_logs",
          "smtp_retry_queue", "domains", "emails")


def upgrade():
    db = op.get_bind()
    legacy = json.loads(DEFAULT_FILE.read_text()) if DEFAULT_FILE.is_file() else None
    if any(db.scalar(sa.text(f"SELECT 1 FROM {table} LIMIT 1")) for table in tables):
        if not legacy or not legacy["users"] or os.getenv("LEGACY_ORGANIZATION") != legacy["organization"]:
            raise RuntimeError("Set LEGACY_ORGANIZATION to the confirmed owner in .env.accounts before migrating historical data")
    directory.create_all(db)
    if legacy and legacy["users"] and not db.scalar(sa.select(organizations.c.id).limit(1)):
        slug = legacy["organization"]
        db.execute(organizations.insert().values(id=1, slug=slug, name=slug))
        for index, (email, (salt, digest)) in enumerate(legacy["users"].items()):
            db.execute(users.insert().values(organization_id=1, email=email, salt=salt,
                                             password_hash=digest, role="admin" if index == 0 else "member"))
    # Every pre-migration row has the same owner. Never retain a default
    # owner for new writes. Each MySQL ALTER is independently restartable.
    for table in tables:
        if not any(c["name"] == "organization_id" for c in sa.inspect(db).get_columns(table)):
            changes = ["ADD COLUMN organization_id BIGINT NOT NULL DEFAULT 1",
                       f"ADD INDEX ix_{table}_organization_id (organization_id)"]
            if table in ("emails", "domains"):
                field = table[:-1]
                original = [i for i in sa.inspect(db).get_indexes(table)
                            if i["unique"] and i["column_names"] == [field]]
                if len(original) != 1:
                    raise RuntimeError(f"Check unique index on {table}.{field}")
                changes.extend([f"DROP INDEX `{original[0]['name']}`",
                                f"ADD INDEX ix_{table}_{field} ({field})",
                                f"ADD UNIQUE INDEX uq_{table}_org_{field} (organization_id, {field})"])
            op.execute(f"ALTER TABLE {table} " + ", ".join(changes))
        op.execute(f"ALTER TABLE {table} ALTER COLUMN organization_id DROP DEFAULT")


def downgrade():
    raise RuntimeError("Restore a pre-migration backup. Merging organizations would expose private records.")
