"""Global directory, accessed only for authentication and membership."""
import sqlalchemy as sa

directory = sa.MetaData()
organizations = sa.Table(
    "organizations", directory,
    sa.Column("id", sa.BigInteger, primary_key=True),
    sa.Column("slug", sa.String(48), unique=True, nullable=False),
    sa.Column("name", sa.String(100), nullable=False),
)
users = sa.Table(
    "workspace_users", directory,
    sa.Column("id", sa.BigInteger, primary_key=True),
    sa.Column("organization_id", sa.BigInteger, sa.ForeignKey("organizations.id"), nullable=False),
    sa.Column("email", sa.String(254), nullable=False),
    sa.Column("salt", sa.String(32), nullable=False),
    sa.Column("password_hash", sa.String(64), nullable=False),
    sa.Column("role", sa.String(12), nullable=False),
    sa.UniqueConstraint("organization_id", "email", name="uq_workspace_email"),
)

workspace_sessions = sa.Table(
    "workspace_sessions", directory,
    sa.Column("digest", sa.String(64), primary_key=True),
    sa.Column("user_id", sa.BigInteger, sa.ForeignKey("workspace_users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("salt", sa.String(32), nullable=False),
    sa.Column("role", sa.String(12), nullable=False),
    sa.Column("expires_at", sa.DateTime, nullable=False, index=True),
)
