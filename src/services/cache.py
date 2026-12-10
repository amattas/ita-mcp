"""Optional Redis cache for Matrix search responses and the Matrix web key.

With ``REDIS_URL`` set, ``get_cache()`` returns a ``Cache`` over that Redis; without
it there is no cache and every search goes to Matrix. Nothing is written to disk.

The cache never fails a tool call: any Redis error (outage, timeout, auth, a value
that is not JSON) is logged as a warning, counts as a miss, and starts a 30 s
backoff during which Redis is not contacted at all. The parts of ``REDIS_URL`` that
can carry a password are registered with the log redaction before anything logs.

Environment:
    REDIS_URL             redis:// or rediss:// URL; unset disables caching.
    CACHE_KEY_PREFIX      prefix of every key (default ``ita-mcp:``).
    CACHE_TTL_SEARCH      seconds a search response is served from Redis
                          (default 3600; 0 disables response caching).
    CACHE_TTL_MATRIX_KEY  seconds the Matrix web key is kept (default 30 days;
                          0 keeps it out of Redis, in process memory only).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import urllib.parse
from collections.abc import Callable
from typing import Any

import redis

from ..log_redaction import (
    MIN_REDACTED_LENGTH,
    register_secrets,
    safe_url,
    url_secrets,
)

logger = logging.getLogger(__name__)

DEFAULT_KEY_PREFIX = "ita-mcp:"
DEFAULT_SEARCH_TTL = 60 * 60  # 1 hour: stale-but-fresh-enough for date sweeps
DEFAULT_MATRIX_KEY_TTL = 30 * 24 * 3600  # 30 days
# Socket timeouts keep a hung Redis from stalling a tool call for long.
_SOCKET_TIMEOUT_SECONDS = 2.0
_BACKOFF_SECONDS = 30.0

# Indirection so tests can substitute an in-process Redis.
_redis_from_url: Callable[..., redis.Redis] = redis.Redis.from_url


def _ttl_from_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = -1
    if value < 0:
        logger.warning(
            "%s must be a whole number of seconds >= 0 (got %r); using %d",
            name,
            raw,
            default,
        )
        return default
    return value


def search_ttl() -> int:
    """Seconds a search response stays in Redis (CACHE_TTL_SEARCH); 0 disables."""
    return _ttl_from_env("CACHE_TTL_SEARCH", DEFAULT_SEARCH_TTL)


def matrix_key_ttl() -> int:
    """Seconds the Matrix web key stays in Redis (CACHE_TTL_MATRIX_KEY); 0 disables."""
    return _ttl_from_env("CACHE_TTL_MATRIX_KEY", DEFAULT_MATRIX_KEY_TTL)


def search_key(payload: dict[str, Any]) -> str:
    """Stable cache key for a Matrix /v1/search request body."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return "search:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class Cache:
    """JSON values in Redis under a key prefix; never raises into the caller."""

    def __init__(
        self,
        client: redis.Redis,
        prefix: str = DEFAULT_KEY_PREFIX,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.client = client
        self._prefix = prefix
        self._clock = clock
        self._down_until = 0.0

    @classmethod
    def from_env(cls) -> Cache | None:
        """A cache over ``REDIS_URL``, or None when it is unset or invalid.

        Does not connect: the first get or set does.
        """
        url = os.getenv("REDIS_URL")
        if not url:
            logger.info("REDIS_URL not set - Matrix responses are not cached")
            return None
        register_secrets(*url_secrets(url))
        try:
            client = _redis_from_url(
                url,
                decode_responses=True,
                socket_timeout=_SOCKET_TIMEOUT_SECONDS,
                socket_connect_timeout=_SOCKET_TIMEOUT_SECONDS,
            )
        except ValueError as exc:
            # The type only: redis-py's message can echo the URL.
            logger.error(
                "REDIS_URL is not a valid Redis URL (%s); caching disabled",
                type(exc).__name__,
            )
            return None
        password = urllib.parse.urlsplit(url).password
        if password and len(urllib.parse.unquote(password)) < MIN_REDACTED_LENGTH:
            logger.warning(
                "REDIS_URL password is under %d characters, so log redaction cannot "
                "mask it. Use a long random password (for example: openssl rand "
                "-hex 24).",
                MIN_REDACTED_LENGTH,
            )
        prefix = os.getenv("CACHE_KEY_PREFIX") or DEFAULT_KEY_PREFIX
        logger.info("Redis cache enabled at %s", safe_url(url))
        return cls(client, prefix)

    def _available(self) -> bool:
        return self._clock() >= self._down_until

    def _failed(self, operation: str, exc: Exception) -> None:
        self._down_until = self._clock() + _BACKOFF_SECONDS
        logger.warning(
            "Redis cache %s failed (%s: %s); continuing without the cache for %d s",
            operation,
            type(exc).__name__,
            exc,
            _BACKOFF_SECONDS,
        )

    def get(self, key: str) -> Any | None:
        """The decoded value, or None on a miss, during a backoff or on any error."""
        if not self._available():
            return None
        try:
            raw = self.client.get(self._prefix + key)
            return None if raw is None else json.loads(str(raw))
        except Exception as exc:
            self._failed("get", exc)
            return None

    def set(self, key: str, value: Any, ttl: int) -> bool:
        """Store ``value`` as JSON for ``ttl`` seconds; False if it was not stored.

        A ``ttl`` of 0 or less means "do not cache": nothing is sent to Redis (which
        rejects such an expiry) and no backoff starts.
        """
        if ttl <= 0 or not self._available():
            return False
        try:
            self.client.set(
                self._prefix + key, json.dumps(value, separators=(",", ":")), ex=ttl
            )
        except Exception as exc:
            self._failed("set", exc)
            return False
        return True


_lock = threading.Lock()
_cache: Cache | None = None
_loaded = False


def get_cache() -> Cache | None:
    """The process-wide cache, built from the environment on first use."""
    global _cache, _loaded
    with _lock:
        if not _loaded:
            _cache = Cache.from_env()
            _loaded = True
        return _cache


def reset_cache() -> None:
    """Forget the process-wide cache; the next get_cache() reads the environment."""
    global _cache, _loaded
    with _lock:
        _cache, _loaded = None, False
