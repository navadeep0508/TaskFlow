"""Small in-memory sliding-window rate limiter used for auth, API and AI calls.

Single-process only. For multi-worker deployments put a shared limiter at the
reverse proxy (documented in docs/DEPLOYMENT.md).
"""

import threading
import time
from collections import defaultdict, deque


class RateLimiter:
    def __init__(self):
        self._hits = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key, limit, window_seconds):
        if limit is None or limit <= 0:
            return True
        now = time.monotonic()
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] <= now - window_seconds:
                bucket.popleft()
            if len(bucket) >= limit:
                return False
            bucket.append(now)
            return True

    def reset(self, key=None):
        with self._lock:
            if key is None:
                self._hits.clear()
            else:
                self._hits.pop(key, None)


limiter = RateLimiter()


def client_key(prefix, request_obj):
    forwarded = request_obj.headers.get("X-Forwarded-For", "")
    ip = forwarded.split(",")[0].strip() if forwarded else (request_obj.remote_addr or "unknown")
    return f"{prefix}:{ip}"
