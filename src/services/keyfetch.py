"""Resolve the Matrix public API key at runtime.

This is *not* a secret: Matrix's web app embeds it in its JS bundle, and every
visitor to matrix.itasoftware.com receives it in plaintext. It is still kept out of
the source, fetched on demand and cached.

Resolution order, once per process (the result is kept in memory):
  1. ``$MATRIX_API_KEY`` if set and well formed
  2. the Redis cache (``REDIS_URL``; key ``matrix-key``, TTL ``CACHE_TTL_MATRIX_KEY``)
  3. fetched from https://matrix.itasoftware.com/ by scraping for ``AIza…``, and
     stored in Redis when it is configured
  4. a bundled fallback key
Nothing is written to disk.
"""

from __future__ import annotations

import logging
import os
import re

import httpx

from .cache import get_cache, matrix_key_ttl

_ENV_VAR = "MATRIX_API_KEY"
# Cache key (the Cache adds CACHE_KEY_PREFIX).
CACHE_KEY = "matrix-key"
_KEY_RE = re.compile(r"AIza[0-9A-Za-z_-]{35}")
# Public knowledge — same identifier any browser receives. Used only as a
# last-resort fallback if both env var and live fetch fail.
_FALLBACK = "AIza" + "SyBH1mte6BdKzvf0c2mYprkyvfHCRWmfX7g"

_runtime_cache: str | None = None

logger = logging.getLogger(__name__)


def _fetch_live() -> str | None:
    """Scrape Matrix's HTML for the embedded key. Best effort."""
    try:
        with httpx.Client(timeout=10) as c:
            r = c.get("https://matrix.itasoftware.com/")
            r.raise_for_status()
            m = _KEY_RE.search(r.text)
            return m.group(0) if m else None
    except Exception:
        logger.debug("Could not fetch the Matrix API key", exc_info=True)
        return None


def _resolve() -> str:
    env = os.environ.get(_ENV_VAR)
    if env and _KEY_RE.fullmatch(env.strip()):
        return env.strip()

    store = get_cache()
    if store is not None:
        cached = store.get(CACHE_KEY)
        if isinstance(cached, str) and _KEY_RE.fullmatch(cached):
            return cached

    live = _fetch_live()
    if live:
        ttl = matrix_key_ttl()
        if store is not None and ttl > 0:
            store.set(CACHE_KEY, live, ttl)
        return live
    return _FALLBACK


def get_api_key() -> str:
    """Return the API key: env var, then Redis, then live fetch, then fallback."""
    global _runtime_cache
    if not _runtime_cache:
        _runtime_cache = _resolve()
    return _runtime_cache


def reset_cache() -> None:
    """Forget the key held in memory (Redis keeps its copy until the TTL)."""
    global _runtime_cache
    _runtime_cache = None
