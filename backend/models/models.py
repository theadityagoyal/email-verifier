from sqlalchemy import (
    Column, Computed, ForeignKey, BigInteger, String, Boolean, Integer,
    DateTime, Float, Text, Enum as SAEnum, JSON, CheckConstraint, Index
)
from sqlalchemy.dialects.mysql import DATETIME
from models.tenant import Owned
from sqlalchemy.orm import DeclarativeBase, deferred
import enum

from utils.timezone import utc_now_naive


class Base(DeclarativeBase):
    pass


class EmailStatus(str, enum.Enum):
    verified = "verified"
    invalid = "invalid"
    risky = "risky"
    processing = "processing"
    deliverable = "deliverable"
    trusted = "trusted"
    probably_valid = "probably_valid"
    unconfirmed = "unconfirmed"
    uncertain = "uncertain"
    undeliverable = "undeliverable"
    error = "error"


class JobStatus(str, enum.Enum):
    pending = "pending"
    processing = "processing"
    completed = "completed"
    failed = "failed"
    # NEW: graceful cancellation support. A job moves here only after the
    # background worker actually observes Job.cancel_requested and stops
    # submitting further work — never set directly by the cancel request
    # itself (see api/v1/endpoints/bulk.py + tasks/bulk_processor.py).
    cancelled = "cancelled"


# ── Notifications ─────────────────────────────────────────────────────────

class NotificationType(str, enum.Enum):
    success = "success"
    error = "error"
    warning = "warning"
    info = "info"


class NotificationPriority(str, enum.Enum):
    low = "low"
    medium = "medium"
    high = "high"


class Email(Owned, Base):
    __tablename__ = "emails"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    email = Column(String(255), nullable=False, index=True)
    domain = Column(String(255), nullable=True, index=True)
    status = Column(
        SAEnum(EmailStatus),
        nullable=False,
        default=EmailStatus.processing,
    )
    syntax_valid = Column(Boolean, default=False)
    domain_exists = Column(Boolean, default=False)
    mx_found = Column(Boolean, default=False)
    smtp_valid = Column(Boolean, default=False)
    disposable = Column(Boolean, default=False)
    role_based = Column(Boolean, default=False)
    catch_all = Column(Boolean, default=False)
    score = Column(Integer, default=0)
    verified_at = Column(DateTime, nullable=True, index=True)
    job_id = Column(String(100), nullable=True, index=True)

    # ── Smart verification result reuse (TTL tracking) ──
    dns_checked_at = Column(DateTime, nullable=True, index=True)
    smtp_checked_at = Column(DateTime, nullable=True, index=True)

    # ── Phase 1: SMTP outcome enum ──
    smtp_outcome = Column(String(30), nullable=True)       # VALID, INVALID, CATCH_ALL, GREYLISTED, ...
    smtp_diagnostics = Column(JSON, nullable=True)
    smtp_response_code = Column(Integer, nullable=True)    # raw 3-digit SMTP code

    # ── Phase 2: Status/confidence split + reason codes ──
    sub_status = Column(String(50), nullable=True)         # mailbox_confirmed, catch_all_masked, ...
    confidence = Column(String(10), nullable=True)         # High, Medium, Low
    reason_code = Column(String(50), nullable=True)        # MACHINE-readable code

    # ── Phase 5: SPF/DMARC presence signals ──
    spf_valid = Column(Boolean, nullable=True)             # SPF record exists (presence only)
    dmarc_valid = Column(Boolean, nullable=True)           # DMARC record exists (presence only)

    # ── Terminal error state (see migration a9c4d7e2f5b1) ──
    # Human-readable message set only when status == EmailStatus.error
    # (verification pipeline crashed mid-run). NULL for every other status.
    verification_error = Column(Text, nullable=True)
    verdict = deferred(Column(String(10), Computed("""CASE
 WHEN status = 'processing' THEN 'processing'
 WHEN status = 'error' THEN 'error'
 WHEN disposable IS TRUE THEN 'unsafe'
 WHEN status IN ('verified','deliverable','trusted','probably_valid') THEN
   CASE WHEN catch_all IS TRUE THEN 'risky' ELSE 'safe' END
 WHEN status = 'uncertain' THEN 'unknown'
 WHEN status IN ('risky','unconfirmed') THEN 'risky'
 ELSE 'unsafe' END""", persisted=False)))

    __table_args__ = (
        Index('ix_email_org_domain_summary', 'organization_id', 'domain', 'verdict', 'created_at',
              'verified_at', 'disposable', 'role_based', 'catch_all'),
        Index('ix_email_org_recent', 'organization_id', 'verified_at', 'id'),
        Index('ix_email_org_flags', 'organization_id', 'status', 'disposable', 'role_based', 'catch_all'),
        Index('ix_email_org_job_verdict', 'organization_id', 'job_id', 'verdict'),
        Index('uq_emails_org_email', 'organization_id', 'email', unique=True),
        CheckConstraint('score >= 0 AND score <= 100', name='check_score_range'),
        Index('ix_emails_created_at', 'created_at'),
        Index('ix_emails_verdict_created', 'verdict', 'created_at'),
        Index('ix_emails_job_updated', 'job_id', 'updated_at'),
        Index('ix_emails_verdict_reason', 'verdict', 'reason_code', 'smtp_outcome'),
        Index('ix_emails_score', 'score'),
        Index('ix_emails_reason_code', 'reason_code'),
        Index('ix_emails_domain_created_at', 'domain', 'created_at'),
        Index('ix_emails_domain_summary', 'domain', 'created_at', 'status', 'disposable', 'role_based', 'catch_all', 'verified_at'),
        Index('ix_emails_domain_status', 'domain', 'status'),
        Index('ix_emails_status', 'status'),
        Index('ix_emails_job_id_status', 'job_id', 'status'),
    )
    created_at = Column(DateTime, default=utc_now_naive)
    updated_at = Column(DateTime, default=utc_now_naive, onupdate=utc_now_naive)


class JobResult(Owned, Base):
    __tablename__ = "job_results"
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    job_id = Column(String(100), ForeignKey("jobs.job_id", ondelete="CASCADE"), nullable=False)
    email = Column(String(255), nullable=False)
    bucket = Column(String(16), nullable=False)
    payload = Column(JSON, nullable=False)
    __table_args__ = (
        Index('ix_result_org_job_bucket', 'organization_id', 'job_id', 'bucket', 'id'),
        Index("uq_job_address", "job_id", "email", unique=True),
    )


class DeliveryFeedback(Owned, Base):
    __tablename__ = "delivery_feedback"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    email_id = Column(BigInteger, ForeignKey("emails.id", ondelete="CASCADE"), nullable=False)
    source_time = Column(DateTime().with_variant(DATETIME(fsp=6), "mysql"))
    checked_at = Column(DateTime, nullable=False)
    recorded_at = Column(DateTime, nullable=False)
    provider = Column(String(64), nullable=False)
    verdict = Column(String(16), nullable=False)
    outcome = Column(String(16), nullable=False)
    __table_args__ = (
        Index("uq_delivery_check", "email_id", "checked_at", unique=True),
        Index("ix_delivery_window", "organization_id", "recorded_at"),
    )


class Domain(Owned, Base):
    __tablename__ = "domains"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    domain = Column(String(255), nullable=False, index=True)
    mx_records = Column(JSON, nullable=True)
    # NOTE: The following columns are legacy and unused; aggregates are computed
    #       dynamically from the emails table for dashboards.
    total_emails = Column(Integer, default=0)
    verified_count = Column(Integer, default=0)
    invalid_count = Column(Integer, default=0)
    risky_count = Column(Integer, default=0)
    bounce_rate = Column(Float, default=0.0)
    __table_args__ = (
        Index('uq_domains_org_domain', 'organization_id', 'domain', unique=True),
        CheckConstraint('bounce_rate >= 0.0 AND bounce_rate <= 100.0', name='check_bounce_rate_range'),
    )
    created_at = Column(DateTime, default=utc_now_naive)
    updated_at = Column(DateTime, default=utc_now_naive, onupdate=utc_now_naive)


class Job(Owned, Base):
    __tablename__ = "jobs"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    job_id = Column(String(100), unique=True, nullable=False, index=True)
    recovery_count = Column(Integer, nullable=False, server_default="0")
    file_name = Column(String(500), nullable=True)
    s3_key = Column(String(500), nullable=True)
    status = Column(
        SAEnum(JobStatus),
        nullable=False,
        default=JobStatus.pending,
    )
    current_stage = Column(String(20), nullable=False, default='uploading')
    progress_percent = Column(Integer, nullable=False, default=0)
    estimated_time_remaining = Column(Integer, nullable=True)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    error_details = Column(JSON, nullable=True)
    total = Column(Integer, default=0)
    processed = Column(Integer, default=0)
    verified = Column(Integer, default=0)
    invalid = Column(Integer, default=0)
    risky = Column(Integer, default=0)
    error_message = Column(Text, nullable=True)
    # NEW: cooperative cancellation flag. Set to True by
    # POST /api/v1/jobs/{job_id}/cancel; the background worker
    # (tasks/bulk_processor.py) polls this periodically and stops
    # submitting new work once it sees it, then flips `status` to
    # JobStatus.cancelled itself. Already-processed emails are never
    # touched — each one commits independently as it completes.
    cancel_requested = Column(Boolean, nullable=False, default=False)

    # ── Smart verification result reuse — bulk job metrics ──────────────────
    # duplicate_emails_removed: rows in the uploaded file that normalized to
    #   an email already seen earlier in the SAME file (deduped before `total`
    #   is set — `total` is always the post-dedup unique count).
    # reused_results: emails in this job whose final result came entirely
    #   from an existing, still-fresh DB record (no DNS/SMTP I/O at all).
    # newly_verified: emails that needed at least one real DNS or SMTP check
    #   (brand new email, or an expired/missing TTL window).
    # dns_checks_saved / smtp_checks_saved: count of times a real DNS or SMTP
    #   check was skipped specifically because a fresh cached value existed.
    duplicate_emails_removed = Column(Integer, nullable=False, default=0)
    reused_results = Column(Integer, nullable=False, default=0)
    newly_verified = Column(Integer, nullable=False, default=0)
    dns_checks_saved = Column(Integer, nullable=False, default=0)
    smtp_checks_saved = Column(Integer, nullable=False, default=0)

    # Phase 6: force_fresh flag for bulk jobs — when True, bypass TTL cache
    # and force fresh DNS/SMTP checks for all emails in this job.
    force_fresh = Column(Boolean, nullable=False, default=False)

    __table_args__ = (
        CheckConstraint('progress_percent >= 0 AND progress_percent <= 100', name='check_progress_range'),
        CheckConstraint('total >= 0', name='check_total_nonnegative'),
        CheckConstraint('processed >= 0', name='check_processed_nonnegative'),
        CheckConstraint('verified >= 0', name='check_verified_nonnegative'),
        CheckConstraint('invalid >= 0', name='check_invalid_nonnegative'),
        CheckConstraint('risky >= 0', name='check_risky_nonnegative'),
        Index('ix_jobs_status', 'status'),
        Index('ix_jobs_created_at', 'created_at'),
    )
    created_at = Column(DateTime, default=utc_now_naive)
    updated_at = Column(DateTime, default=utc_now_naive, onupdate=utc_now_naive)


class ApiKey(Owned, Base):
    """
    API keys for the external developer platform (/api/external/v1/*).
    We store only the SHA-256 hash of the key — never the plaintext.
    Keys are created/managed via scripts/manage_api_keys.py or the admin
    dashboard (/api/v1/admin/api-keys).
    """
    __tablename__ = "api_keys"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    key_hash = Column(String(64), unique=True, nullable=False, index=True)
    key_prefix = Column(String(20), nullable=False, unique=True)
    name = Column(String(255), nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    rate_limit_per_min = Column(Integer, default=60, nullable=False)
    bulk_limit_per_hour = Column(Integer, default=5, nullable=False)
    last_used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utc_now_naive)


class ApiKeyUsageLog(Owned, Base):
    """
    Lightweight per-request usage log for external API keys. Powers the
    admin dashboard's usage chart (verify vs bulk calls per day) and the
    total-calls / last-used columns on the API Keys table.

    Kept intentionally minimal — no FK constraint (consistent with this
    project's existing pattern of not enforcing hard FKs, e.g. Email.job_id),
    just an indexed api_key_id column.
    """
    __tablename__ = "api_key_usage_logs"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    api_key_id = Column(BigInteger, nullable=False, index=True)
    endpoint = Column(String(20), nullable=False)  # "verify" | "bulk"
    status_code = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=utc_now_naive, index=True)


class Notification(Owned, Base):
    """
    Global, in-app notifications surfaced via the header notification bell.
    Single-tenant for now (no user/tenant scoping column) — every row is
    visible to every viewer of the dashboard. Kept deliberately generic
    (title/message/type/priority/metadata) so a `user_id` column can be
    added later without changing the shape of existing rows or the API
    contract; every write path goes through services/notification_service.py
    so that's the only place such a change would need to happen.
    """
    __tablename__ = "notifications"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    title = Column(String(255), nullable=False)
    message = Column(Text, nullable=False)
    type = Column(SAEnum(NotificationType), nullable=False, default=NotificationType.info)
    priority = Column(SAEnum(NotificationPriority), nullable=False, default=NotificationPriority.medium)
    is_read = Column(Boolean, nullable=False, default=False)
    # Mapped to a DB column literally named "metadata" (matches the
    # requested schema), but exposed under a different Python attribute
    # name because `metadata` is reserved on every SQLAlchemy Declarative
    # model (Base.metadata is the schema/table registry) and would collide.
    extra_data = Column("metadata", JSON, nullable=True)
    created_at = Column(DateTime, default=utc_now_naive)
    updated_at = Column(DateTime, default=utc_now_naive, onupdate=utc_now_naive)

    __table_args__ = (
        Index('ix_notifications_created_at', 'created_at'),
        Index('ix_notifications_is_read', 'is_read'),
    )


class SmtpRetryQueue(Owned, Base):
    """
    Delayed retry queue for greylisted (450/451/452) SMTP outcomes.

    Flow:
      1) verify_email() gets GREYLISTED outcome → inserts row with
         attempt=1, next_retry_at=now+INITIAL_DELAY, status='pending'
      2) Background poller (retry_scheduler.py) picks up rows where
         status='pending' AND next_retry_at <= now
      3) For each row, retries SMTP against stored mx_host first,
         then falls back to mx_records on connection error
      4) If still GREYLISTED and attempt < max_attempts:
            attempt += 1
            next_retry_at = now + min(INITIAL_DELAY * MULTIPLIER^(attempt-1), MAX_DELAY)
         else if final outcome (VALID/INVALID/CATCH_ALL/other):
            upsert final result to emails table, mark queue row 'completed'
         else (max attempts exhausted):
            upsert final greylisted_unconfirmed to emails, mark queue 'failed'

    The queue is completely decoupled from Job — retries fire for ANY
    verification source (single API, external API, bulk upload) because
    they're enqueued from verify_email() itself.
    """
    __tablename__ = "smtp_retry_queue"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    email = Column(String(255), nullable=False, index=True)
    domain = Column(String(255), nullable=False)
    mx_host = Column(String(255), nullable=False)       # specific MX used on initial attempt
    mx_records = Column(JSON, nullable=False)           # full list for fallback on retry
    # Zero is a deferred first check. Positive values count scheduled retries.
    attempt = Column(Integer, nullable=False, default=1)
    max_attempts = Column(Integer, nullable=False, default=4)
    next_retry_at = Column(DateTime, nullable=False, index=True)
    last_outcome = Column(String(30), nullable=False)   # always 'GREYLISTED' on insert
    last_smtp_code = Column(Integer, nullable=True)
    last_response = Column(Text, nullable=True)
    job_id = Column(String(100), nullable=True, index=True)
    status = Column(String(20), nullable=False, default='pending')  # pending, completed, failed
    created_at = Column(DateTime, default=utc_now_naive)
    updated_at = Column(DateTime, default=utc_now_naive, onupdate=utc_now_naive)

    __table_args__ = (
        Index('ix_retry_org_job_state', 'organization_id', 'job_id', 'status', 'next_retry_at'),
        Index('ix_retry_org_due', 'organization_id', 'status', 'next_retry_at', 'id'),
        Index('idx_retry_pending', 'status', 'next_retry_at'),
    )
