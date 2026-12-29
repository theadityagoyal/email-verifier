"""Per-process HTTP counters and bounded expensive report concurrency."""
import asyncio
from collections import Counter
from time import monotonic

from starlette.responses import JSONResponse
from utils.config import settings

REPORTS = {"/api/v1/" + p for p in (
    "emails/export", "domains/export", "domains/report", "tools/quality", "tools/compare",
    "tools/benchmark", "tools/providers",
)}


class Monitor:
    def __init__(self):
        self.started = monotonic()
        self.totals = Counter()
        self.active = self.running = self.waiting = 0
        self.slots = asyncio.Semaphore(settings.REPORT_CONCURRENCY)

    def snapshot(self):
        return dict(uptime_seconds=int(monotonic()-self.started), active=self.active,
                    running_reports=self.running, waiting_reports=self.waiting,
                    report_limit=settings.REPORT_CONCURRENCY, counters=dict(self.totals))

    async def admit(self):
        if self.waiting >= 4 * settings.REPORT_CONCURRENCY:
            self.totals["report_rejections"] += 1
            return False
        self.waiting += 1
        try:
            await asyncio.wait_for(self.slots.acquire(), timeout=settings.REPORT_WAIT_SECONDS)
        except TimeoutError:
            self.totals["report_rejections"] += 1
            return False
        finally:
            self.waiting -= 1
        self.running += 1
        return True

    def release(self):
        self.running -= 1
        self.slots.release()


monitor = Monitor()


class CapacityMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = monotonic()
        code = 500
        admitted = False
        monitor.active += 1

        async def capture(message):
            nonlocal code
            if message["type"] == "http.response.start":
                code = message["status"]
            await send(message)

        try:
            if scope["path"].rstrip("/") in REPORTS and scope["method"] == "GET":
                admitted = await monitor.admit()
                if not admitted:
                    return await JSONResponse({"detail":"Report queue busy. Retry shortly."},
                        status_code=503, headers={"Retry-After":"10"})(scope, receive, capture)
            await self.app(scope, receive, capture)
        finally:
            if admitted:
                monitor.release()
            monitor.active -= 1
            monitor.totals[f"http_{code//100}xx"] += 1
            duration = monotonic()-started
            monitor.totals["request_ms"] += round(duration*1000)
            if duration >= 5:
                monitor.totals["slow_requests"] += 1
