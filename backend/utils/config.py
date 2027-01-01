from pydantic import Field, field_validator, TypeAdapter
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import List
import json


class Settings(BaseSettings):
    # Database
    DATABASE_URL: str
    DB_CONNECT_TIMEOUT: int = 10
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_POOL_TIMEOUT: int = 30
    DB_POOL_RECYCLE: int = 1800
    DEBUG_SQL: bool = False

    # AWS
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    AWS_REGION: str = "ap-south-1"
    S3_BUCKET_NAME: str = "email-verifier-uploads"

    # Application
    AUTH_PROXY_HOST: str = ""
    API_JOB_STATUS_PER_MIN: int = Field(120, ge=1)
    API_JOB_EXPORT_PER_MIN: int = Field(10, ge=1)
    DEBUG: bool = False
    API_DOCS_ENABLED: bool = True
    LOG_LEVEL: str = "INFO"
    CORS_ORIGINS: str = '["http://localhost:3000"]'


    # Outgoing account mail is separate from SMTP verification probes.
    RESET_APP_URL: str = ""
    RESET_MAIL_FROM: str = ""
    RESET_SES_REGION: str = ""
    RESET_SES_ACCESS_KEY_ID: str = ""
    RESET_SES_SECRET_ACCESS_KEY: str = ""
    RESET_SMTP_HOST: str = ""
    RESET_SMTP_PORT: int = 587
    RESET_SMTP_USER: str = ""
    RESET_SMTP_PASSWORD: str = ""

    DNS_SERVERS: List[str] = ["8.8.8.8", "1.1.1.1", "8.8.4.4", "1.0.0.1"]
    DNS_TIMEOUT: float = Field(1.5, gt=0, le=30)

    @field_validator("DNS_SERVERS")
    @classmethod
    def validate_resolvers(cls, values):
        from ipaddress import ip_address
        if not values:
            raise ValueError("Specify at least one DNS resolver")
        return [str(ip_address(value)) for value in values]

    # SMTP
    # Fail closed until the operator has verified outbound identity and reputation.
    SES_QUEUE_URL: str = ""
    SES_TOPIC_ARN: str = ""
    SES_ORGANIZATION_ID: int = 0
    SMTP_CHECKS_PAUSED: bool = True
    SMTP_POLICY_COOLDOWN: int = Field(1800, ge=60, le=86400)
    SMTP_TIMEOUT: int = 6
    SMTP_TIMEOUT_TRUSTED: int = 2
    SMTP_RETRIES: int = Field(0, ge=0)
    SMTP_PROVIDER_CONCURRENCY: int = Field(4, ge=1, le=100)
    SMTP_PROVIDER_STARTS_PER_SECOND: int = Field(4, ge=1, le=100)
    SMTP_PROVIDER_WAIT: float = Field(10, ge=0, le=60)
    SMTP_ADAPTIVE_MAX_TIMEOUT: int = Field(12, ge=1, le=60)
    SMTP_MAX_WORKERS: int = 20
    SMTP_MAX_MX_TO_TRY: int = 2
    SMTP_SENDER_EMAIL: str = "verify@emailchecker.com"
    SMTP_HELO_DOMAIN: str = "emailchecker.com"

    # ── SMTP Greylisting Retry Queue (Phase 4) ─────────────────────────────────
    # Master switch for the delayed retry scheduler
    SMTP_RETRY_ENABLED: bool = True
    SMTP_RETRY_WORKERS: int = Field(4, ge=1, le=16)
    # Initial delay before first retry (seconds) — 5 min
    SMTP_RETRY_INITIAL_DELAY: int = 300
    # Maximum delayed attempts after the initial check
    SMTP_RETRY_MAX_ATTEMPTS: int = 4
    # Exponential backoff multiplier — 5m → 15m → 45m → capped at 1h
    SMTP_RETRY_MULTIPLIER: float = 3.0
    # Cap on delay between retries (seconds) — 1 hour
    SMTP_RETRY_MAX_DELAY: int = 3600

    # Exact workspace slug and account pairs, configured by the operator.
    PLATFORM_ADMINS: list[tuple[str, str]] = Field(default_factory=list)
    WORKSPACE_WEBHOOKS: dict[str, dict[str, str]] = Field(default_factory=dict)
    ANALYTICS_DATABASE_URL: str = ""
    REPORT_CONCURRENCY: int = Field(3, ge=1, le=32)
    REPORT_WAIT_SECONDS: float = Field(5, ge=0.1, le=60)
    CONTACT_IMPORTS: dict[str, dict[str, dict[str, str]]] = Field(default_factory=dict)
    DISPOSABLE_REFRESH_COOLDOWN: int = Field(3600, ge=1)

    # Disposable email checker
    DISPOSABLE_CACHE_TTL: int = 86400  # 24 hours
    DISPOSABLE_SOURCES: List[str] | str = [
        "https://raw.githubusercontent.com/disposable-email-domains/disposable-email-domains/master/disposable_email_blocklist.conf",
        "https://raw.githubusercontent.com/FGRibreau/mailchecker/master/list.txt",
    ]

    # ── Smart verification result reuse ─────────────────────────────────────
    # Master switch — if False, every verification always does a full
    # DNS+SMTP check regardless of any existing DB record (old behavior).
    RESULT_REUSE_ENABLED: bool = True
    # Syntax + disposable checks are pure/cheap (no I/O) and are ALWAYS
    # recomputed fresh — they have no TTL setting because caching them
    # would save nothing and could go stale for free.
    # DNS + MX results are the slowest-changing signal (domain existence,
    # mail server config rarely churns) — long TTL.
    DNS_MX_TTL_DAYS: int = 60
    # SMTP acceptance + catch-all behavior can change more often (mailbox
    # provisioning, greylisting, catch-all toggled) — shorter TTL.
    SMTP_TTL_DAYS: int = 30

    @field_validator("DISPOSABLE_SOURCES", mode="before")
    @classmethod
    def parse_sources(cls, value):
        if isinstance(value, str):
            # Some .env writers percent-encode JSON delimiter quotes.
            value = json.loads(value.replace("%22", '"'))
        return TypeAdapter(List[str]).validate_python(value)

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def cors_origins_list(self) -> List[str]:
        return json.loads(self.CORS_ORIGINS)


settings = Settings()
