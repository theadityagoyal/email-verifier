import asyncio
from models.tenant import organization_ids, organization_scope
from models.database import analytics_engine, api_engine, bind_api_loop, sync_engine
from sqlalchemy import text
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.datastructures import MutableHeaders
import time

from fastapi import Depends
from api.v1.endpoints import auth
from api.v1.router import api_router
from api.external.v1.router import api_external_router
from utils.config import settings
from utils.logging import configure_logging, get_logger
from utils.executor import shutdown_executor, init_executor
from models.database import check_database_connection, ApiSession


configure_logging()
logger = get_logger(__name__)

from tasks import ses_feedback, workspace_automation
from services import crm_sync
from services.monitoring import CapacityMiddleware
from tasks.retry_scheduler import start_retry_scheduler, stop_retry_scheduler
from tasks.job_watchdog import start_job_watchdog, stop_job_watchdog


async def _reconcile_orphaned_jobs():
    """Single-worker deployment. Resume each interrupted upload at most once."""
    from sqlalchemy import select
    from models.models import Job, JobStatus
    from utils.timezone import utc_now_naive
    from tasks.bulk_processor import process_bulk_job_sync

    async with ApiSession() as session:
        jobs = (await session.scalars(select(Job).where(
            Job.status.in_([JobStatus.pending, JobStatus.processing])).with_for_update())).all()
        resume = []
        for job in jobs:
            if job.cancel_requested:
                job.status = JobStatus.cancelled
            elif job.s3_key and not job.recovery_count:
                job.recovery_count = 1
                resume.append((job.job_id, job.s3_key))
                continue
            else:
                job.status = JobStatus.failed
                job.error_message = "Interrupted upload. Retry to resume saved progress."
            job.current_stage = job.status.value
            job.completed_at = utc_now_naive()
        await session.commit()
    for job_id, key in resume:
        task = asyncio.create_task(asyncio.to_thread(process_bulk_job_sync, job_id, key))
        _background.add(task)
        task.add_done_callback(_background.discard)


_background = set()


@asynccontextmanager
async def lifespan(app: FastAPI):
    from utils.file_utils import UPLOAD_BASE_DIR
    from validators.smtp_policy import restore_cooldowns, save_cooldowns
    restore_cooldowns(UPLOAD_BASE_DIR)
    bind_api_loop(asyncio.get_running_loop())
    # Initialize executor
    init_executor()
    logger.info("application_startup", workers=settings.SMTP_MAX_WORKERS)

    periodic = []
    try:
        # Check database connection
        db_connected = await check_database_connection()
        if not db_connected:
            logger.warning("database_connection_failed_on_startup")
        else:
            logger.info("database_connection_verified")

        # FIX: clean up any jobs left mid-flight by a previous crash/restart —
        # closes the "stuck at Processing forever" bug at its root.
        if db_connected:
            for org in await asyncio.to_thread(organization_ids):
                with organization_scope(org):
                    await _reconcile_orphaned_jobs()

        # Check for weak default configurations
        warnings = []

        if settings.DEBUG:
            warnings.append("DEBUG mode is enabled. This should be disabled in production!")

        origins = settings.cors_origins_list
        if "*" in origins or (len(origins) == 1 and origins[0] in ["*", "http://*", "https://*"]):
            warnings.append("CORS configuration is too permissive (allows all origins). This is a security risk!")

        for warning in warnings:
            logger.warning(f"weak_default_detected: {warning}")

        if not warnings:
            logger.info("no_weak_defaults_detected")

        start_retry_scheduler()

        # Reconciles bulk jobs orphaned by a crash/restart mid-processing —
        # see tasks/job_watchdog.py. Safety net for the "stuck at Processing
        # forever" failure mode; the in-loop status flip in bulk_processor.py
        # handles the common case, this catches whatever slips through.
        start_job_watchdog()
        ses_feedback.start()
        periodic.append(asyncio.create_task(workspace_automation.run()))

        periodic.append(asyncio.create_task(crm_sync.run()))
        yield
    finally:
        for task in periodic:
            task.cancel()
        await asyncio.gather(*periodic, return_exceptions=True)
        await asyncio.to_thread(ses_feedback.shutdown)
        await asyncio.to_thread(stop_retry_scheduler, wait=True)
        await asyncio.to_thread(stop_job_watchdog, wait=True)
        if _background:
            await asyncio.gather(*tuple(_background), return_exceptions=True)
        # A slow single check can finish after its HTTP response deadline.
        from api.v1.endpoints.verify import _active_checks
        if _active_checks:
            await asyncio.gather(*tuple(_active_checks), return_exceptions=True)
        from services.deletion import finish_deletions
        await finish_deletions()
        await asyncio.to_thread(shutdown_executor, wait=True)
        bind_api_loop(None)
        if analytics_engine is not None:
            await analytics_engine.dispose()
        await api_engine.dispose()
        await asyncio.to_thread(sync_engine.dispose)
        logger.info("application_shutdown")
        save_cooldowns(UPLOAD_BASE_DIR)


app = FastAPI(
    title="Email Verification System",
    description="Production-ready email verification API with bulk processing and analytics",
    version="1.0.0",
    docs_url="/docs" if settings.API_DOCS_ENABLED else None,
    redoc_url="/redoc" if settings.API_DOCS_ENABLED else None,
    openapi_url="/openapi.json" if settings.API_DOCS_ENABLED else None,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    expose_headers=[
        "WWW-Authenticate", "Content-Disposition", "Retry-After",
        "X-Original-Available", "X-Available-Results", "X-Job-Total",
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)


class RequestTiming:
    """Set headers without wrapping every response in a second streaming task."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        start = time.perf_counter()

        async def send_response(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if scope["path"].startswith("/api/"):
                    headers["Cache-Control"] = "private, no-store"
                duration = round((time.perf_counter() - start) * 1000, 2)
                headers["X-Process-Time-Ms"] = str(duration)
                logger.info("request", method=scope["method"], route=getattr(scope.get("route"), "path", "unmatched"), status=message["status"], ms=duration)
            await send(message)

        with organization_scope(None):
            await self.app(scope, receive, send_response)


app.add_middleware(CapacityMiddleware)
app.add_middleware(RequestTiming)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    # A missing field can put the entire submitted object in the validation
    # error. Redact authentication inputs even when the location is a parent.
    errors = []
    for item in exc.errors():
        location = {str(part).lower() for part in item.get("loc", ())}
        if (request.url.path.startswith("/api/v1/auth/") or
                location.intersection({"authorization", "x-api-key", "password", "token"})):
            item = {**item, "input": "[redacted]"}
        errors.append(item)
    return await request_validation_exception_handler(request, RequestValidationError(errors))


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error("unhandled_exception", path=request.url.path, error=str(exc), exc_info=True)
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error. Please try again later."},
    )


app.include_router(auth.router)
app.include_router(api_router, dependencies=[Depends(auth.require_session)])
app.include_router(api_external_router)


@app.get("/health", tags=["Health"])
async def health():
    return {"status": "ok", "version": "1.0.0"}

@app.get("/ready", tags=["Health"])
async def ready():
    try:
        async with asyncio.timeout(3):
            async with api_engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse(status_code=503, content={"status": "database unavailable"})
    return {"status": "ready"}
