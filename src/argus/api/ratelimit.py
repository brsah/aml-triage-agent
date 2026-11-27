"""Fixed-window rate limiting: in-memory (one replica) or Redis (shared across replicas)."""

from __future__ import annotations

import threading
import time
from typing import Any, Protocol


class RateLimiter(Protocol):
    """``hit`` returns (allowed, seconds until the window resets)."""

    def hit(self, key: str, limit: int, window_s: int = 60) -> tuple[bool, int]:
        """Count one request for ``key``."""
        ...


class MemoryRateLimiter:
    """Thread-safe counters per (key, window); old windows are pruned as time moves on."""

    def __init__(self, clock: Any = time.time) -> None:
        self._clock = clock
        self._counts: dict[tuple[str, int], int] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window_s: int = 60) -> tuple[bool, int]:
        """Allow up to ``limit`` hits per ``window_s`` seconds."""
        now = self._clock()
        window = int(now // window_s)
        with self._lock:
            if len(self._counts) > 10_000:
                self._counts = {k: v for k, v in self._counts.items() if k[1] >= window}
            count = self._counts.get((key, window), 0) + 1
            self._counts[(key, window)] = count
        return count <= limit, int(window_s - now % window_s) + 1


class RedisRateLimiter:
    """INCR + EXPIRE per window in Redis (ElastiCache / Azure Cache)."""

    def __init__(self, client: Any, prefix: str = "argus:rl") -> None:
        self._redis = client
        self._prefix = prefix

    @classmethod
    def from_url(cls, url: str) -> RedisRateLimiter:
        """Connect with TLS when the URL uses ``rediss://``."""
        import redis

        return cls(redis.Redis.from_url(url, socket_timeout=0.5, socket_connect_timeout=0.5))

    def hit(self, key: str, limit: int, window_s: int = 60) -> tuple[bool, int]:
        """Allow up to ``limit`` hits per window; fail open if Redis is unreachable."""
        now = time.time()
        bucket = f"{self._prefix}:{key}:{int(now // window_s)}"
        retry = int(window_s - now % window_s) + 1
        try:
            pipe = self._redis.pipeline()
            pipe.incr(bucket)
            pipe.expire(bucket, window_s + 1)
            count = int(pipe.execute()[0])
        except Exception:  # availability over strictness; the 429 path is a safeguard
            return True, retry
        return count <= limit, retry
