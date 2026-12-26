"""Workspace controls live independently of deletable verification records."""
from sqlalchemy import BigInteger, Column, DateTime, Index, Integer, String, Boolean

from models.models import Base
from models.tenant import Owned
from utils.timezone import utc_now_naive


class Suppression(Owned, Base):
    __tablename__ = "suppressions"
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    target = Column(String(255), nullable=False)
    reason = Column(String(32), nullable=False)
    created_at = Column(DateTime, nullable=False, default=utc_now_naive)
    __table_args__ = (Index("uq_suppression", "organization_id", "target", unique=True),)


class Activity(Owned, Base):
    __tablename__ = "workspace_activity"
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    actor = Column(String(255), nullable=False)
    action = Column(String(64), nullable=False)
    detail = Column(String(512), nullable=False, default="")
    units = Column(BigInteger, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=utc_now_naive)
    __table_args__ = (Index("ix_activity_date", "organization_id", "created_at"),)


class Subscription(Owned, Base):
    __tablename__ = "workspace_plans"
    organization_id = Column(BigInteger, primary_key=True, autoincrement=False)
    name = Column(String(64), nullable=False, default="Standard")
    credits = Column(BigInteger, nullable=True)
    expires_at = Column(DateTime)
    active = Column(Boolean, nullable=False, default=True)
    recheck_days = Column(Integer, nullable=True)
    next_run = Column(DateTime)
    webhook = Column(Boolean, nullable=False, default=False)
    event_cursor = Column(BigInteger, nullable=False, default=0)
