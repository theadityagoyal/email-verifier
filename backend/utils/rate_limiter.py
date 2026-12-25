"""
Simple in-memory, sliding-window rate limiter for the external API.

NOTE: This is per-process. If the backend ever scales to multiple instances/
containers, each instance will track its own limits independently (so the
effective global limit becomes limit * instance_count). For a single-instance
deployment (current setup — see docker-compose.yml) this is accurate.
If you scale out horizontally later, swap this for a Redis-backed limiter.
"""
import time
import threading
from collections import deque
from math import ceil


class RateLimiter:
    def __init__(self):
        self._buckets: dict[str, deque[float]] = {}
        self._expires: dict[str, float] = {}
        self._next_sweep = 0.0
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        """
        Check whether `key` is allowed one more request under `limit` per
        `window_seconds`.

        Returns:
            (allowed: bool, retry_after_seconds: int)
        """
        if limit <= 0 or window_seconds <= 0:
            return False, max(1, window_seconds)
        with self._lock:
            now = time.monotonic()
            if now >= self._next_sweep:
                for expired in [k for k, end in self._expires.items() if end <= now]:
                    del self._buckets[expired]
                    del self._expires[expired]
                self._next_sweep = now + 60
            timestamps = self._buckets.setdefault(key, deque())
            cutoff = now - window_seconds

            # Drop timestamps outside the current window
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()

            if len(timestamps) >= limit:
                retry_after = ceil(timestamps[0] + window_seconds - now)
                return False, max(retry_after, 1)

            timestamps.append(now)
            self._expires[key] = now + window_seconds
            return True, 0


# Separate limiters for verify (per-minute) and bulk (per-hour) so a burst
# of single verifications never eats into the bulk-upload quota or vice versa.
verify_rate_limiter = RateLimiter()
bulk_rate_limiter = RateLimiter()