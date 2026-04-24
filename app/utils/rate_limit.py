from __future__ import annotations

from collections import defaultdict, deque
from threading import Lock
from time import time


class SlidingWindowRateLimiter:
    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def _prune(self, bucket: deque[float], *, now: float, window_seconds: int) -> None:
        boundary = now - window_seconds
        while bucket and bucket[0] <= boundary:
            bucket.popleft()

    def is_limited(self, key: str, *, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time()
        with self._lock:
            bucket = self._events[key]
            self._prune(bucket, now=now, window_seconds=window_seconds)
            if len(bucket) < limit:
                return False, 0

            retry_after = max(1, int(window_seconds - (now - bucket[0])))
            return True, retry_after

    def record_failure(self, key: str, *, window_seconds: int) -> None:
        now = time()
        with self._lock:
            bucket = self._events[key]
            self._prune(bucket, now=now, window_seconds=window_seconds)
            bucket.append(now)

    def clear(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)


rate_limiter = SlidingWindowRateLimiter()
