"""Persist hashed workspace sessions across deployments."""
from alembic import op
import sqlalchemy as sa

revision = "14a082e738c5"
down_revision = "fb271be54981"
branch_labels = depends_on = None


def upgrade():
    # Fresh installs may have created this table in the directory bootstrap.
    if sa.inspect(op.get_bind()).has_table("workspace_sessions"):
        return
    op.create_table("workspace_sessions",
        sa.Column("digest", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("workspace_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("salt", sa.String(32), nullable=False),
        sa.Column("role", sa.String(12), nullable=False),
        sa.Column("expires_at", sa.DateTime, nullable=False, index=True))


def downgrade():
    op.drop_table("workspace_sessions")
