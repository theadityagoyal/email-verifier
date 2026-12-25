"""Immutable upload results and event time for SES feedback."""
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME
from alembic import op

revision = "d85e901fa731"
down_revision = "c048ead7fe10"
branch_labels = depends_on = None


def upgrade():
    op.add_column("jobs", sa.Column("recovery_count", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("delivery_feedback", sa.Column("source_time", sa.DateTime().with_variant(DATETIME(fsp=6), "mysql")))
    op.create_table("job_results",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer, "sqlite"), primary_key=True),
        sa.Column("organization_id", sa.BigInteger(), nullable=False, index=True),
        sa.Column("job_id", sa.String(100), sa.ForeignKey("jobs.job_id", ondelete="CASCADE"), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("bucket", sa.String(16), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Index("uq_job_address", "job_id", "email", unique=True))


def downgrade():
    op.drop_table("job_results")
    op.drop_column("delivery_feedback", "source_time")
    op.drop_column("jobs", "recovery_count")
