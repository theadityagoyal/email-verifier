from validators.syntax_validator import canonical_email
from pydantic import BaseModel, field_validator, computed_field
from typing import Optional, Dict, List
from datetime import datetime, date
from models.models import EmailStatus, JobStatus, NotificationType, NotificationPriority


# ── Dashboard component schemas ──────────────────────────────────────────────

class FlaggedOverview(BaseModel):
    """Overview of flagged emails (disposable, role-based, catch-all) for the dashboard."""
    total_flagged: int
    total_flagged_trend_pct: float
    high_priority: int
    high_priority_trend_pct: float
    flag_rate: float
    flag_rate_trend_pct: float
    last_7_days: int
    last_7_days_trend_pct: float

    model_config = {"from_attributes": True}


class DomainSummary(BaseModel):
    """Summary statistics for domains across the dashboard."""
    avg_reputation: int
    avg_reputation_trend_pct: float
    high_risk_count: int
    high_risk_trend_pct: float
    total_domains: int
    total_domains_trend_pct: float
    improving_count: int
    improving_trend_pct: float

    model_config = {"from_attributes": True}


# ── Request schemas ──────────────────────────────────────────────────────────

class EmailVerifyRequest(BaseModel):
    email: str
    force_fresh: bool = False

    @field_validator("email")
    @classmethod
    def strip_email(cls, v: str) -> str:
        value = canonical_email(v)
        if len(value) > 255:
            raise ValueError("Email exceeds the 255 character storage limit")
        return value


# ── Response schemas ─────────────────────────────────────────────────────────

class EmailVerifyResponse(BaseModel):
    email: str
    domain: Optional[str]
    status: EmailStatus
    syntax_valid: bool
    domain_exists: Optional[bool] = None      # None = unknown (error), bool = checked
    mx_found: Optional[bool] = None           # None = unknown (error), bool = checked
    smtp_valid: Optional[bool] = None         # None = unknown (error), bool = checked
    disposable: Optional[bool] = None         # None = unknown (error), bool = checked
    role_based: Optional[bool] = None         # None = unknown (error), bool = checked
    catch_all: Optional[bool] = None          # None = unknown (error), bool = checked
    score: Optional[int] = None               # None = unknown (error), int = computed
    username_quality: Optional[str] = None
    username_flags: Optional[list[str]] = None
    verified_at: Optional[datetime]

    # Verification pipeline error (distinct from "invalid" = syntax/format wrong)
    verification_error: Optional[str] = None

    # New: MX records from real DNS lookup (None when skipped/reused)
    mx_records: Optional[List[str]] = None

    # ── Smart verification result reuse metadata ──
    dns_checked_at: Optional[datetime] = None
    smtp_checked_at: Optional[datetime] = None
    record_existed: bool = False
    dns_reused: bool = False
    smtp_reused: bool = False
    dns_check_applicable: bool = True
    smtp_check_applicable: bool = True

    # ── Phase 1: SMTP outcome enum ──
    smtp_outcome: Optional[str] = None       # VALID, INVALID, CATCH_ALL, GREYLISTED, ...
    smtp_diagnostics: Optional[dict] = None
    mail_provider: Optional[str] = None
    provider_source: Optional[str] = None
    assessment: Optional[dict] = None
    delivery_history: Optional[dict] = None

    @computed_field
    @property
    def result(self) -> str:
        from utils.status_buckets import classify_email_bucket
        return classify_email_bucket(self.status, self.disposable, self.role_based, self.catch_all)

    smtp_response_code: Optional[int] = None # raw 3-digit SMTP code

    # ── Phase 2: Status/confidence split + reason codes ──
    sub_status: Optional[str] = None         # mailbox_confirmed, catch_all_masked, greylisted_unconfirmed, ...
    confidence: Optional[str] = None         # High, Medium, Low
    reason_code: Optional[str] = None        # MACHINE-readable code

    # ── Phase 5: SPF/DMARC presence signals ──
    spf_valid: Optional[bool] = None         # SPF record exists
    dmarc_valid: Optional[bool] = None       # DMARC record exists

    # ── Task 1: Probe mismatch flag (informational, no DB column) ──
    probe_mismatch: Optional[bool] = None    # True when EVASION_SUSPECTED detected

    model_config = {"from_attributes": True}



class JobStatusResponse(BaseModel):
    """
    Response shape for GET /api/v1/jobs/{job_id} (the endpoint the frontend
    polls every 2s while a bulk job is running — see BulkUploadPage.jsx's
    pollJob()).

    FIX (progress % stuck bug): this schema previously only declared
    job_id/file_name/status/total/processed/verified/invalid/risky.
    FastAPI's response_model strips any attribute not declared here — so
    even though tasks/bulk_processor.py's _update_job_counter() was
    correctly computing and saving progress_percent/current_stage/
    estimated_time_remaining to the DB on every processed email, those
    fields never made it into the polled response. The frontend's merge
    logic only overwrites keys that are actually present in the response,
    so progress_percent silently froze at whatever value happened to load
    initially from GET /jobs (the jobs-list endpoint, which has no
    response_model and therefore leaked every SQLAlchemy attribute
    through unfiltered — which is why the very first render was correct
    and every poll after that was not).

    All fields below already exist on the Job DB model (models/models.py)
    and were already being populated — this change only makes them visible
    in the API response. Purely additive / backward compatible.

    The bulk endpoints refresh `verified`, `risky`, and `invalid` from the
    saved upload results when available, falling back to linked Email rows
    for legacy uploads. Retry totals describe the current queue separately.
    """
    job_id: str
    file_name: Optional[str]
    status: JobStatus
    total: int
    processed: int
    verified: int
    invalid: int
    risky: int
    retry_pending: int = 0
    retry_due: int = 0
    retry_exhausted: int = 0
    retry_oldest_due_seconds: int = 0
    error_count: int = 0
    unknown: int = 0

    # ── NEW: previously silently stripped from this response ──────────────
    updated_at: Optional[datetime] = None
    current_stage: Optional[str] = None
    progress_percent: int = 0
    estimated_time_remaining: Optional[int] = None
    cancel_requested: bool = False
    created_at: Optional[datetime] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    error_message: Optional[str] = None

    # ── NEW: smart verification result reuse — bulk job metrics ────────────
    # duplicate_emails_removed / reused_results / newly_verified /
    # dns_checks_saved / smtp_checks_saved map 1:1 to the Job model columns
    # (see models/models.py). unique_emails / total_emails_seen /
    # cache_hit_rate are NOT stored columns — they're computed and filled in
    # by the endpoint handler (api/v1/endpoints/bulk.py get_job_status)
    # since they're trivially derivable from the stored counters and don't
    # need their own DB column.
    duplicate_emails_removed: int = 0
    reused_results: int = 0
    newly_verified: int = 0
    dns_checks_saved: int = 0
    smtp_checks_saved: int = 0
    unique_emails: int = 0          # == total (post-dedup count); aliased here for API clarity
    total_emails_seen: int = 0      # == total + duplicate_emails_removed (pre-dedup row count)
    cache_hit_rate: float = 0.0     # fully reused / processed * 100
    force_fresh: bool = False

    model_config = {"from_attributes": True}

    @field_validator('total', 'processed', 'verified', 'invalid', 'risky')
    @classmethod
    def count_must_be_non_negative(cls, v):
        if v < 0:
            raise ValueError('Count must be non-negative')
        return v

    @field_validator('progress_percent')
    @classmethod
    def progress_percent_must_be_valid(cls, v):
        if not 0 <= v <= 100:
            raise ValueError('Progress percent must be between 0 and 100')
        return v


class BulkUploadResponse(BaseModel):
    suppressed: int = 0
    job_id: str
    message: str
    total_emails: int
    # NEW: rows removed because they normalized to an email already seen
    # earlier in the SAME uploaded file (dedup happens before `total_emails`
    # is computed, so total_emails is always the post-dedup unique count).
    duplicate_emails_removed: int = 0

    model_config = {"from_attributes": True}


class JobCancelResponse(BaseModel):
    """Response for POST /jobs/{job_id}/cancel. Cancellation is cooperative —
    this confirms the *request* was recorded, not that the job has stopped
    yet. Poll GET /jobs/{job_id} (status becomes 'cancelled') to know when
    the background worker has actually exited."""
    message: str
    job_id: str
    status: str


# ── List/pagination schemas ───────────────────────────────────────────────────

class PaginatedEmailsResponse(BaseModel):
    bucket_counts: dict[str, int]
    items: list[EmailVerifyResponse]
    total: int
    page: int
    size: int
    pages: int

    model_config = {"from_attributes": True}


class DomainStats(BaseModel):
    domain: str
    total_emails: int = 0
    safe_count: int = 0
    risky_count: int = 0
    unknown_count: int = 0
    unsafe_count: int = 0
    processing_count: int = 0
    risk_percent: float = 0.0
    trust_score: int = 0
    verdict: str = "Low Sample"
    disposable_count: int = 0
    role_based_count: int = 0
    catch_all_count: int = 0

    mx_records: Optional[List[str]] = None
    mx_status: str = "Unknown"

    first_seen: Optional[datetime] = None

    trend: Optional[str] = "stable"
    trend_delta_pct: Optional[float] = None

    is_new: bool = False
    low_sample: bool = False

    model_config = {"from_attributes": True}

    @field_validator('trust_score')
    @classmethod
    def trust_score_must_be_valid(cls, v):
        if not 0 <= v <= 100:
            raise ValueError('Trust score must be between 0 and 100')
        return v

    @field_validator('risk_percent')
    @classmethod
    def risk_percent_must_be_valid(cls, v):
        if not 0 <= v <= 100:
            raise ValueError('Risk percent must be between 0 and 100')
        return v


class DailyVolumeStats(BaseModel):
    error: int = 0
    date: str
    safe: int = 0
    risky: int = 0
    unknown: int = 0
    unsafe: int = 0
    processing: int = 0

    model_config = {"from_attributes": True}

    @field_validator('safe', 'risky', 'unsafe', 'processing')
    @classmethod
    def validate_counts_non_negative(cls, v):
        if v < 0:
            raise ValueError('Count must be non-negative')
        return v


class ActiveJob(BaseModel):
    job_id: str
    file_name: Optional[str] = None
    progress_percent: int
    processed: int
    total: int

    model_config = {"from_attributes": True}

    @field_validator('progress_percent')
    @classmethod
    def progress_percent_must_be_valid(cls, v):
        if not 0 <= v <= 100:
            raise ValueError('Progress percent must be between 0 and 100')
        return v

    @field_validator('processed', 'total')
    @classmethod
    def count_must_be_non_negative(cls, v):
        if v < 0:
            raise ValueError('Count must be non-negative')
        return v


class FlaggedOverview(BaseModel):
    """Overview of flagged emails (disposable, role-based, catch-all) for the dashboard."""
    total_flagged: int
    total_flagged_trend_pct: float
    high_priority: int
    high_priority_trend_pct: float
    flag_rate: float
    flag_rate_trend_pct: float
    last_7_days: int
    last_7_days_trend_pct: float

    model_config = {"from_attributes": True}


class DomainSummary(BaseModel):
    """Summary statistics for domains across the dashboard."""
    avg_reputation: int
    avg_reputation_trend_pct: float
    high_risk_count: int
    high_risk_trend_pct: float
    total_domains: int
    total_domains_trend_pct: float
    improving_count: int
    improving_trend_pct: float

    model_config = {"from_attributes": True}


class DomainOverview(BaseModel):
    """High-level overview of all domains for the dashboard."""
    total_domains: int
    total_emails: int
    safe: int
    risky: int
    unknown: int = 0
    unsafe: int
    processing: int
    error: int
    flagged_domains: int
    disposable_domains: int
    catch_all_domains: int
    no_mx_domains: int
    high_risk_domains: int = 0
    new_domains_count: int
    average_risk_percent: float
    average_trust_score: int

    model_config = {"from_attributes": True}


class PaginatedDomainsResponse(BaseModel):
    """Paginated response for domain listings."""
    items: List[DomainStats]
    total: int
    page: int
    size: int
    pages: int
    sort_by: Optional[str] = None
    sort_order: str = "desc"

    model_config = {"from_attributes": True}


class DashboardStats(BaseModel):
    total_emails: int
    per_status_counts: Dict[str, int]  # verified, deliverable, trusted, probably_valid, risky, unconfirmed, uncertain, invalid, undeliverable, processing, error
    bucket_counts: Dict[str, int]      # safe, risky, unsafe, processing, error
    trust_score: int                   # 0-100
    flagged_counts: Dict[str, int]     # disposable, role_based, catch_all
    daily_volume: List[DailyVolumeStats] # each: {date, safe, risky, unsafe, processing}
    active_job: Optional[ActiveJob] = None

    # ── Powers the enhanced Status Breakdown card ────────────────────────────
    per_status_trend: Dict[str, int] = {}      # raw count delta per status vs previous 24h
    bucket_trend_pct: Dict[str, float] = {}    # % change per bucket vs previous 24h
    total_emails_trend_pct: float = 0.0        # % change in total email count vs previous 24h
                                                # (powers the "Total Emails" stat card trend arrow)
    verification_speed: float = 0.0            # emails/sec, live (last 5 min window)
    avg_processing_time_ms: Optional[float] = None  # avg time from created_at -> verified_at, last 24h

    # ── Powers the Flagged Emails card + Worst Domains card (Overview/Summary rows) ─
    flagged_overview: FlaggedOverview
    domain_summary: DomainSummary

    generated_at: datetime                     # server timestamp this response was built at;
                                                # frontend derives "2 min ago" / "Just now" from this
    last_sync_at: Optional[datetime] = None    # actual last verification time from DB (MAX(verified_at))

    model_config = {"from_attributes": True}

    @field_validator('trust_score')
    @classmethod
    def trust_score_must_be_valid(cls, v):
        if not 0 <= v <= 100:
            raise ValueError('Trust score must be between 0 and 100')
        return v


# ── Admin — auth ──────────────────────────────────────────────────────────────

class ApiKeyListItem(BaseModel):
    name: Optional[str] = None
    prefix: str
    is_active: bool
    rate_limit_per_min: int
    bulk_limit_per_hour: int
    total_calls: int = 0
    last_used_at: Optional[datetime] = None
    created_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class ApiKeyCreateRequest(BaseModel):
    name: str
    rate_limit_per_min: int = 60
    bulk_limit_per_hour: int = 5

    @field_validator('name')
    @classmethod
    def name_must_not_be_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError('Name cannot be blank')
        return v

    @field_validator('rate_limit_per_min', 'bulk_limit_per_hour')
    @classmethod
    def limit_must_be_positive(cls, v: int) -> int:
        if v <= 0:
            raise ValueError('Limit must be a positive integer')
        return v


class ApiKeyCreateResponse(BaseModel):
    api_key: str  # full plaintext key — shown ONCE, never retrievable again
    prefix: str
    name: str
    rate_limit_per_min: int
    bulk_limit_per_hour: int


class DailyUsageItem(BaseModel):
    date: str
    verify: int = 0
    bulk: int = 0


class ApiKeyUsageResponse(BaseModel):
    prefix: str
    days: int
    daily: List[DailyUsageItem]


# ── Notifications ────────────────────────────────────────────────────────────

class NotificationItem(BaseModel):
    id: int
    title: str
    message: str
    type: NotificationType
    priority: NotificationPriority
    is_read: bool
    # NOTE: intentionally NOT populated via from_attributes/ORM auto-mapping
    # — the DB/ORM attribute is `extra_data` (see models.Notification), so
    # endpoints build this schema explicitly field-by-field. Named `metadata`
    # here (not `extra_data`) to keep the public API contract matching the
    # originally requested shape.
    metadata: Optional[dict] = None
    created_at: datetime
    updated_at: Optional[datetime] = None


class PaginatedNotificationsResponse(BaseModel):
    items: List[NotificationItem]
    total: int
    unread_count: int
    page: int
    size: int
    pages: int


class UnreadCountResponse(BaseModel):
    unread_count: int


class NotificationActionResponse(BaseModel):
    message: str
    id: Optional[int] = None
    count: Optional[int] = None
