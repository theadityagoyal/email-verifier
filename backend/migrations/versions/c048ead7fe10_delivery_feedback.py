"""Workspace delivery evidence for each distinct mailbox check."""
from alembic import op
import sqlalchemy as sa

revision = "c048ead7fe10"
down_revision = "b74ac981fe23"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "delivery_feedback",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("organization_id", sa.BigInteger(), nullable=False, index=True),
        sa.Column("email_id", sa.BigInteger(), sa.ForeignKey("emails.id", ondelete="CASCADE"), nullable=False),
        sa.Column("checked_at", sa.DateTime(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Index("uq_delivery_check", "email_id", "checked_at", unique=True),
        sa.Index("ix_delivery_window", "organization_id", "recorded_at"),
    )


def downgrade():
    op.drop_table("delivery_feedback")
