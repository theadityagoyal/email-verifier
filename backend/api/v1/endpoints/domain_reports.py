import asyncio
from services import domain_report as report
from services.domain_age import domain_age
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, case, cast, func, Integer, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from services.dashboard_cache import cached_read
from models.tenant import current_org
from models.database import get_db
from models.models import Email, Domain
from schemas.schemas import DomainStats, DomainOverview, PaginatedDomainsResponse
from utils.status_buckets import email_bucket_case as bucket_case
from utils.timezone import utc_now_naive
from .dashboard_common import (
    _day_start, IST_OFFSET, NEW_DOMAIN_DAYS, LOW_SAMPLE_THRESHOLD,
    RISK_HEALTHY_MAX, RISK_WATCH_MAX, TREND_DELTA_PCT, TREND_WINDOW_DAYS,
)
from .email_reports import _display_reason, _upload_scope

router = APIRouter(tags=["Dashboard"])


LEGACY_SORT_MAP = {
    "risk": ("risk_percent", "desc"),
    "total": ("total_emails", "desc"),
    "trust": ("risk_percent", "asc"),
    "domain": ("domain", "asc"),
    "newest": ("first_seen", "desc"),
}

SORTABLE_DOMAIN_FIELDS = {
    "domain", "total_emails", "safe", "risky", "unsafe",
    "risk_percent", "trend", "mx_status", "first_seen",
}
DEFAULT_SORT_BY = "first_seen"
DEFAULT_SORT_ORDER = "desc"

DOMAIN_VERDICT_OPTIONS = {"Healthy", "Watch", "High Risk", "Low Sample"}
DOMAIN_MX_STATUS_OPTIONS = {"Valid", "No MX", "Unknown"}
DOMAIN_FLAG_OPTIONS = {"Disposable", "Role Based", "Catch All"}

def _domain_aggregate_subquery(trend_at: datetime | None = None, *, domains=None, extra=(), scope=None):
    # The generated verdict is indexed with the domain and date fields.
    bucket_expr = Email.verdict

    stmt = (
        select(
            Email.domain.label("domain"),
            func.count(Email.id).label("total_emails"),
            func.sum(case((bucket_expr == "safe", 1), else_=0)).label("safe_count"),
            func.sum(case((bucket_expr == "risky", 1), else_=0)).label("risky_count"),
            func.sum(case((bucket_expr == "unknown", 1), else_=0)).label("unknown_count"),
            func.sum(case((bucket_expr == "unsafe", 1), else_=0)).label("unsafe_count"),
            func.sum(case((bucket_expr == "processing", 1), else_=0)).label("processing_count"),
            func.sum(case((bucket_expr == "error", 1), else_=0)).label("error_count"),
            func.sum(cast(Email.disposable, Integer)).label("disposable_count"),
            func.sum(cast(Email.role_based, Integer)).label("role_based_count"),
            func.sum(cast(Email.catch_all, Integer)).label("catch_all_count"),
            func.min(Email.created_at).label("first_seen"),
        )
        .where(Email.domain.isnot(None))
        .group_by(Email.domain)
    )

    if scope is not None:
        stmt = stmt.where(scope)
    if domains is not None:
        stmt = stmt.where(Email.domain.in_(domains))
    if extra:
        stmt = stmt.add_columns(*extra)
    if trend_at is not None:
        # Share three weekly windows between the dashboard and domain trends.
        window = trend_at - timedelta(days=TREND_WINDOW_DAYS)
        previous = window - timedelta(days=TREND_WINDOW_DAYS)
        prior = previous - timedelta(days=TREND_WINDOW_DAYS)
        prev_window = and_(Email.created_at >= previous, Email.created_at < window)
        stmt = stmt.add_columns(func.count(case((prev_window, 1))).label("previous_seen"))
        classified = bucket_expr.in_(["safe", "risky", "unsafe"])
        bad = bucket_expr.in_(["risky", "unsafe"])
        for label, condition in (
            ("recent", Email.created_at >= window),
            ("prev", prev_window),
            ("prior", and_(Email.created_at >= prior, Email.created_at < previous)),
        ):
            stmt = stmt.add_columns(
                func.count(case((and_(condition, classified), 1))).label(label + "_total"),
                func.count(case((and_(condition, bad), 1))).label(label + "_bad"),
            )

    return stmt.where(Email.organization_id == current_org.get()).subquery()


def _verdict(total_emails: int, risk_percent: float) -> str:
    if total_emails < LOW_SAMPLE_THRESHOLD:
        return "Low Sample"
    if risk_percent < RISK_HEALTHY_MAX:
        return "Healthy"
    if risk_percent < RISK_WATCH_MAX:
        return "Watch"
    return "High Risk"


async def _report_rows(domains, scope=None, session=None):
    from models.database import ApiSession
    from sqlalchemy.exc import DBAPIError
    now = utc_now_naive()
    valid = Email.verdict.notin_(["processing", "error"])
    def count_dates(condition):
        return func.count(case((and_(valid, condition), 1)))

    grouped = _domain_aggregate_subquery(domains=domains, scope=scope, trend_at=now if scope is None else None, extra=[
        func.max(case((valid, Email.verified_at))).label("last_verified"),
        count_dates(Email.verified_at >= now - timedelta(days=7)).label("recent"),
        count_dates(Email.verified_at >= now - timedelta(days=30)).label("month_count"),
        count_dates(Email.verified_at < now - timedelta(days=90)).label("stale"),
    ])
    mx = case((or_(Domain.mx_records.is_(None), func.json_type(Domain.mx_records) == "NULL"), "Unknown"),
              (func.json_length(Domain.mx_records) == 0, "No MX"), else_="Valid")
    stmt = select(grouped, mx.label("mx_status"), Domain.mx_records).outerjoin(
        Domain, and_(grouped.c.domain == Domain.domain, Domain.organization_id == current_org.get()))
    if session is not None:
        records = (await session.execute(stmt)).mappings().all()
    else:
        for attempt in range(2):
            try:
                async with ApiSession() as db:
                    records = (await db.execute(stmt)).mappings().all()
                break
            except DBAPIError as exc:
                if attempt or not exc.connection_invalidated:
                    raise
                await asyncio.sleep(0.2)
    return await asyncio.to_thread(lambda: {
        r.domain.lower(): report.summarize(r, _verdict) for r in records
    })


@cached_read(30)
async def _upload_domain_rows(job_id, db):
    scope = await _upload_scope(job_id=job_id, db=db)
    return await _report_rows(None, scope, db)


@router.get("/domains/report")
async def domain_report(
    page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100),
    search: str = "", risk_filter: str = "", mx_status: str = "", flags: str = "",
    min_emails: int = Query(0, ge=0), volume: str = "", provider: str = "",
    quality: str = "", age: str = "", sort_by: str = "priority", sort_order: str = "desc",
    download: bool = False, job_id: str | None = None, db: AsyncSession = Depends(get_db),
):
    for value, choices in (
        (risk_filter, DOMAIN_VERDICT_OPTIONS), (mx_status, DOMAIN_MX_STATUS_OPTIONS),
        (flags, DOMAIN_FLAG_OPTIONS), (volume, {"1-10", "11-50", "51-100", "101+"}),
        (provider, {"Public","Custom","Disposable"}), (quality, {"Unsafe","Risky","Safe"}),
        (age, {"recent","month_count","stale"}),
    ):
        if value and value not in choices:
            raise HTTPException(422, "Invalid domain filter")
    if sort_by not in (SORTABLE_DOMAIN_FIELDS - {"trend"}) | {"priority","unsafe_rate","risky_rate","last_verified"} or sort_order not in ("asc","desc"):
        raise HTTPException(422, "Invalid domain sort")
    if job_id:
        data = await _upload_domain_rows(job_id=job_id, db=db)
    else:
        data = await report.snapshot(_report_rows)
    rows, overview = await asyncio.to_thread(report.report_view, data, search, risk_filter, mx_status, flags,
                                   min_emails, volume, provider, quality, age, sort_by, sort_order)
    if download:
        return StreamingResponse(report.csv_rows(rows), media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=domains.csv"})
    items = [{k: v for k, v in row.items() if k not in {"mx_records", "trend", "_windows", "_previous_seen"}}
             for row in rows[(page-1)*size:page*size]]
    return {"items": items, "total": len(rows),
            "pages": (len(rows)+size-1)//size, "overview": overview}


@router.get("/domains/age")
def get_domain_age(domain: str = Query(min_length=1, max_length=255)):
    return domain_age(domain)


@router.get("/domains/details")
@cached_read()
async def domain_details(domain: str = Query(min_length=1, max_length=255), db: AsyncSession = Depends(get_db), job_id: str | None = None):
    now = utc_now_naive()
    bucket = bucket_case()
    where = Email.domain == domain
    if job_id:
        where = and_(where, await _upload_scope(job_id=job_id, db=db))
    mx = await db.scalar(select(Domain.mx_records).where(Domain.domain == domain))
    dns = (await db.execute(select(Email.spf_valid, Email.dmarc_valid, Email.dns_checked_at)
           .where(where, Email.dns_checked_at.isnot(None))
           .order_by(Email.dns_checked_at.desc(), Email.id.desc()).limit(1))).mappings().first()
    count = func.count().label("amount")
    effective = _display_reason().label("reason_code")
    reasons = (await db.execute(select(effective, count)
               .where(where, bucket.in_(["risky","unsafe","error"]), Email.reason_code.isnot(None))
               .group_by(effective).order_by(count.desc(), effective).limit(5))).mappings().all()
    period = case((Email.verified_at >= now-timedelta(days=7), "recent"), else_="previous")
    results = (await db.execute(select(period.label("period"), bucket.label("result"), count)
               .where(where, Email.verified_at >= now-timedelta(days=14), Email.verified_at <= now)
               .group_by(period, bucket))).all()
    windows = {name: dict(safe=0, risky=0, unsafe=0) for name in ("recent","previous")}
    for name, result, amount in results:
        if result in windows[name]:
            windows[name][result] = amount
    return {"mx": mx, "dns": dns, "reasons": reasons, "windows": windows}


def _domain_overview(data, start):
    rows = data.values()
    metrics = {name: sum(row.get(field, 0) for row in rows) for name, field in (
        ("total_emails", "total_emails"), ("safe", "safe_count"), ("risky", "risky_count"),
        ("unsafe", "unsafe_count"), ("unknown", "unknown_count"), ("processing", "processing_count"), ("error", "error_count"),
    )}
    risks = [r["risk_percent"] for r in rows if r["classified"]]
    average = sum(risks) / len(risks) if risks else 0
    return DomainOverview(
        **metrics, total_domains=len(data),
        flagged_domains=sum(bool(r["disposable_count"] or r["role_based_count"] or r["catch_all_count"]) for r in rows),
        disposable_domains=sum(r["disposable_count"] > 0 for r in rows),
        catch_all_domains=sum(r["catch_all_count"] > 0 for r in rows),
        high_risk_domains=sum(r["verdict"] == "High Risk" for r in rows),
        no_mx_domains=sum(r["mx_status"] == "No MX" for r in rows),
        new_domains_count=sum(r["first_seen"] is not None and r["first_seen"] >= start for r in rows),
        average_risk_percent=round(average, 1),
        average_trust_score=round(100 - average) if risks else 0,
    )


@router.get("/domains/overview", response_model=DomainOverview)
@cached_read()
async def get_domains_overview(db: AsyncSession = Depends(get_db)):
    data = await report.snapshot(_report_rows)
    return await asyncio.to_thread(_domain_overview, data, _day_start(NEW_DOMAIN_DAYS, utc_now_naive()) - IST_OFFSET)


async def _legacy_rows(search, risk_filter, mx_status, flags, min_emails, sort_by, sort_order):
    data = await report.snapshot(_report_rows)
    # The original endpoint ignored unknown filter values.
    rows, _ = await asyncio.to_thread(
        report.report_view, data, search or "",
        risk_filter if risk_filter in DOMAIN_VERDICT_OPTIONS else "",
        mx_status if mx_status in DOMAIN_MX_STATUS_OPTIONS else "",
        flags if flags in DOMAIN_FLAG_OPTIONS else "",
        min_emails or 0, "", "", "", "", sort_by, sort_order, True,
    )
    return rows


def _legacy_item(row, with_trend, start):
    delta = row["trend"] if with_trend else None
    return {
        **row,
        "is_new": bool(row["first_seen"] and row["first_seen"] >= start),
        "risk_percent": round(row["risk_percent"] or 0, 1),
        "trust_score": round(100 * row["safe_count"] / row["classified"]) if row["classified"] else 0,
        "trend": None if not with_trend else (
            "up" if delta is not None and delta > TREND_DELTA_PCT else
            "down" if delta is not None and delta < -TREND_DELTA_PCT else "stable"
        ),
        "trend_delta_pct": round(delta, 1) if delta is not None else None,
    }


@router.get("/domains", response_model=PaginatedDomainsResponse)
@cached_read()
async def list_domains(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    search: str | None = Query(default=None),
    sort_by: str | None = Query(default=None),
    sort_order: str = Query(default=DEFAULT_SORT_ORDER),
    sort: str | None = Query(default=None),
    include_trend: bool = True,
    # FIX (audit #2): server-side filters, mirroring the DomainFilters UI.
    risk_filter: str | None = Query(default=None, description=f"One of {sorted(DOMAIN_VERDICT_OPTIONS)}"),
    mx_status: str | None = Query(default=None, description=f"One of {sorted(DOMAIN_MX_STATUS_OPTIONS)}"),
    flags: str | None = Query(default=None, description=f"One of {sorted(DOMAIN_FLAG_OPTIONS)}"),
    min_emails: int | None = Query(default=None, ge=0),
    db: AsyncSession = Depends(get_db),
):
    normalized_order = sort_order.lower() if sort_order else DEFAULT_SORT_ORDER
    if normalized_order not in ("asc", "desc"):
        normalized_order = DEFAULT_SORT_ORDER

    if sort_by and sort_by in SORTABLE_DOMAIN_FIELDS:
        resolved_sort_by = sort_by
        resolved_sort_order = normalized_order
    elif sort and sort in LEGACY_SORT_MAP:
        resolved_sort_by, resolved_sort_order = LEGACY_SORT_MAP[sort]
    else:
        resolved_sort_by, resolved_sort_order = DEFAULT_SORT_BY, DEFAULT_SORT_ORDER

    rows = await _legacy_rows(search, risk_filter, mx_status, flags, min_emails,
                              resolved_sort_by, resolved_sort_order)
    total = len(rows)
    start = _day_start(NEW_DOMAIN_DAYS, utc_now_naive()) - IST_OFFSET
    with_trend = include_trend or resolved_sort_by == "trend"
    items = [DomainStats(**_legacy_item(row, with_trend, start))
             for row in rows[(page-1)*size:page*size]]

    return PaginatedDomainsResponse(
        items=items,
        total=total,
        page=page,
        size=size,
        pages=(total + size - 1) // size,
        sort_by=resolved_sort_by,
        sort_order=resolved_sort_order,
    )


@router.get("/domains/export")
async def export_domains(
    sort_by: str = Query("domain"),
    sort_order: str = Query("asc"),
    search: str | None = Query(default=None),
    risk_filter: str | None = Query(default=None),
    mx_status: str | None = Query(default=None),
    flags: str | None = Query(default=None),
    min_emails: int | None = Query(default=None, ge=0),
    db: AsyncSession = Depends(get_db),
):
    """FIX (audit #8): real full export respecting the current search/filters
    - not just whatever 20 rows happened to be on the current page."""
    if sort_by not in SORTABLE_DOMAIN_FIELDS or sort_order not in ("asc", "desc"):
        raise HTTPException(422, "Invalid sort column or order")
    rows = await _legacy_rows(search, risk_filter, mx_status, flags, min_emails, sort_by, sort_order)
    fields = ["domain", "verdict", "total_emails", "safe_count", "risky_count", "unsafe_count", "unknown_count",
              "disposable_count", "role_based_count", "catch_all_count", "risk_percent",
              "trust_score", "mx_status", "first_seen"]
    start = _day_start(NEW_DOMAIN_DAYS, utc_now_naive()) - IST_OFFSET
    items = (_legacy_item(row, False, start) for row in rows)
    return StreamingResponse(report.csv_rows(items, fields), media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=domains-export.csv"})
