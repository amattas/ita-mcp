"""Tests for the cache facade and its memory/PostgreSQL backends.

The postgres parameter runs only when TEST_DATABASE_URL points at a scratch
database (see docs/getting-started.md, "Tests and lint").
"""

import logging
import os
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from src.services import cache as cache_module
from src.services.cache import (
    Cache,
    CacheConfig,
    MemoryBackend,
    PostgresBackend,
    cache_aside,
    describe_database_url,
    glob_to_like,
)
from tests.conftest import DownPool, FakeClock

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")


@dataclass
class Harness:
    cache: Cache
    advance: Callable[[float], None]


@pytest.fixture(
    params=[
        "memory",
        pytest.param(
            "postgres",
            marks=pytest.mark.skipif(
                not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set"
            ),
        ),
    ]
)
def harness(request: pytest.FixtureRequest) -> Iterator[Harness]:
    if request.param == "memory":
        clock = FakeClock()
        yield Harness(Cache(MemoryBackend(clock=clock)), clock.advance)
        return
    assert TEST_DATABASE_URL
    cache = Cache(PostgresBackend(TEST_DATABASE_URL))
    assert cache.flush_all()
    yield Harness(cache, time.sleep)
    cache.flush_all()
    cache.close()


@pytest.mark.parametrize("value", ["text", "", {"a": [1, 2]}, [1, "x"], 0, False])
def test_round_trip(harness: Harness, value: Any) -> None:
    assert harness.cache.set("k", value, ttl=60)
    assert harness.cache.get("k", default="missing") == value
    assert harness.cache.get("absent", default="missing") == "missing"
    stats = harness.cache.get_stats()
    assert (stats.hits, stats.misses, stats.errors) == (1, 1, 0)


def test_ttl(harness: Harness) -> None:
    cache = harness.cache
    assert cache.set("short", "v", ttl=1)
    assert cache.set("forever", "v", ttl=None)
    assert cache.set("zero", "old", ttl=60)
    assert cache.set("zero", "new", ttl=0) is False
    assert cache.set("neg", "v", ttl=-5) is False
    assert cache.get("zero") is None
    assert cache.get("neg") is None
    assert cache.get("short") == "v"
    harness.advance(1.2)
    assert cache.get("short") is None
    assert cache.get("forever") == "v"


@pytest.mark.parametrize(
    ("pattern", "expected_left"),
    [
        ("matrix:*", {"search:3c4d", "a%c", "a_c", "50%_off_sale", "50xxoff"}),
        (
            "matrix:search:*",
            {"matrix:key", "search:3c4d", "a%c", "a_c", "50%_off_sale", "50xxoff"},
        ),
        (
            "a?c",
            {
                "matrix:key",
                "matrix:search:3c4d",
                "search:3c4d",
                "50%_off_sale",
                "50xxoff",
            },
        ),
        (
            "50%_off*",
            {
                "matrix:key",
                "matrix:search:3c4d",
                "search:3c4d",
                "a%c",
                "a_c",
                "50xxoff",
            },
        ),
    ],
)
def test_delete_and_delete_pattern(
    harness: Harness, pattern: str, expected_left: set[str]
) -> None:
    keys = [
        "matrix:key",
        "matrix:search:3c4d",
        "search:3c4d",
        "a%c",
        "a_c",
        "50%_off_sale",
        "50xxoff",
    ]
    cache = harness.cache
    for key in keys:
        assert cache.set(key, key, ttl=60)
    deleted = cache.delete_pattern(pattern)
    left = {k for k in keys if cache.get(k) is not None}
    assert left == expected_left
    assert deleted == len(keys) - len(expected_left)
    survivor = min(left)
    assert cache.delete(survivor) is True
    assert cache.delete(survivor) is False


@pytest.mark.parametrize(
    ("glob", "like"),
    [
        ("matrix:*", "matrix:%"),
        ("a?c", "a_c"),
        ("50%_off*", "50\\%\\_off%"),
        ("back\\slash", "back\\\\slash"),
        ("[abc]", "[abc]"),
    ],
)
def test_glob_to_like(glob: str, like: str) -> None:
    assert glob_to_like(glob) == like


def test_upsert_overwrites_value_and_resets_ttl(harness: Harness) -> None:
    cache = harness.cache
    assert cache.set("k", "first", ttl=1)
    assert cache.set("k", "second", ttl=None)
    harness.advance(1.2)
    assert cache.get("k") == "second"
    assert cache.set("k", "third", ttl=1)
    harness.advance(1.2)
    assert cache.get("k") is None


class RaisingBackend:
    name = "stub"

    def is_connected(self) -> bool:
        return True

    def __getattr__(self, attr: str) -> Callable[..., Any]:
        def fail(*_: Any) -> Any:
            raise RuntimeError(f"{attr} exploded")

        return fail


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        (lambda c: c.get("k", default="d"), "d"),
        (lambda c: c.set("k", 1, ttl=5), False),
        (lambda c: c.delete("k"), False),
        (lambda c: c.delete_pattern("matrix:*"), 0),
        (lambda c: c.flush_all(), False),
        (lambda c: c.info(), {"backend": "stub"}),
        (lambda c: c.close(), None),
    ],
)
def test_backend_failures_never_raise(
    call: Callable[[Cache], Any], expected: Any, caplog: pytest.LogCaptureFixture
) -> None:
    cache = Cache(RaisingBackend())  # type: ignore[arg-type]
    assert call(cache) == expected
    call(cache)
    assert cache.get_stats().errors == 2
    # Rate limited: two failures of the same method log once.
    assert len([r for r in caplog.records if r.levelname == "ERROR"]) == 1


def test_postgres_backoff() -> None:
    clock = FakeClock()
    backend = PostgresBackend("postgresql://u@127.0.0.1:1/db", clock=clock)
    pool = DownPool()
    backend._pool = pool  # type: ignore[assignment]
    cache = Cache(backend)
    assert cache.is_connected()
    assert cache.get("k", default="d") == "d"
    assert cache.get_stats().errors == 1
    assert not cache.is_connected()
    # While backing off, ops short-circuit without touching the pool.
    assert cache.get("k") is None
    assert cache.set("k", "v") is False
    assert cache.flush_all() is False
    assert cache.delete_pattern("*") == 0
    assert pool.attempts == 1
    clock.advance(30)
    assert cache.is_connected()
    assert cache.get("k") is None
    assert pool.attempts == 2


def test_flush_all_and_info(harness: Harness) -> None:
    cache = harness.cache
    for key in ("a", "b", "c"):
        assert cache.set(key, key, ttl=60)
    info = cache.info()
    assert info["backend"] in {"memory", "postgres"}
    assert set(info) >= {"server_version", "entries", "expired_pending", "table_bytes"}
    assert info["entries"] == 3
    assert cache.flush_all() is True
    assert cache.get("a") is None
    assert cache.info()["entries"] == 0


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        (
            {"CACHE_BACKEND": "memory", "DATABASE_URL": "postgresql://x/y"},
            MemoryBackend,
        ),
        ({"DATABASE_URL": "postgresql://u:pw@127.0.0.1:1/db"}, PostgresBackend),
        ({}, None),
    ],
)
def test_from_env(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], expected: type | None
) -> None:
    monkeypatch.delenv("CACHE_BACKEND", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    cache = Cache.from_env()  # must not attempt a connection
    if expected is None:
        assert cache is None
    else:
        assert cache is not None
        assert isinstance(cache._backend, expected)
        cache.close()


def test_cache_aside_second_call_hits() -> None:
    calls: list[int] = []

    class Client:
        cache = Cache(MemoryBackend())

        @cache_aside(CacheConfig(ttl=60, key_prefix="matrix:locations"))
        def lookup_locations(self) -> list[str]:
            calls.append(1)
            return ["TLV"]

    client = Client()
    assert client.lookup_locations() == ["TLV"]
    assert client.lookup_locations() == ["TLV"]
    assert len(calls) == 1
    assert Client.cache.get_stats().hits == 1


@pytest.mark.parametrize(
    ("url", "database"),
    [
        (
            "postgresql://svc:s3cret@10.236.0.3:5432/ita_mcp?sslmode=require",
            {"host": "10.236.0.3", "dbname": "ita_mcp"},
        ),
        ("host=10.236.0.3 password=s3cret dbname", {"host": "", "dbname": ""}),
    ],
)
def test_describe_database_url_hides_credentials(
    url: str, database: dict[str, str]
) -> None:
    described = describe_database_url(url)
    assert described == database
    assert "s3cret" not in repr(described)


@pytest.mark.parametrize(
    "url", ["postgres://u:PW@[::1/db", "postgresql://u:PW%zz@127.0.0.1:1/db"]
)
def test_malformed_database_url_never_logs_it(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, url: str
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.delenv("CACHE_BACKEND", raising=False)
    monkeypatch.setenv("DATABASE_URL", url)
    cache = Cache.from_env()
    assert cache is not None
    assert not cache.is_connected()
    assert cache.get("search:3c4d", default="d") == "d"
    assert cache.set("search:3c4d", "v") is False
    cache.close()
    assert not [r for r in caplog.records if "PW" in r.getMessage()]
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == 1
    assert "DATABASE_URL is not a valid libpq connection string" in errors[0]


def test_pool_connect_errors_are_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    cache = Cache(PostgresBackend("postgresql://u:PW@127.0.0.1:1/db"))
    # Waits out the 2 s pool timeout.
    assert cache.get("matrix-key", default="d") == "d"
    cache.close()
    pool_records = [r for r in caplog.records if r.name == "psycopg.pool"]
    assert not [
        r for r in pool_records if r.getMessage().startswith("error connecting")
    ]
    assert len([r for r in caplog.records if r.name == "src.services.cache"]) == 1


# ita-mcp: the process-wide cache and its TTLs (the siblings keep the singleton in
# server.py and expose it through cache tools; ita-mcp has no cache tools).


# The fake password is "Secr3t" and "Passw0rd" joined by a character that needs
# percent-encoding in a URL; libpq and urllib split the unencoded forms differently.
ENCODED = "postgresql://svc:Secr3t%40Passw0rd@db.test:5432/ita_mcp?sslmode=require"
RAW_AT = "postgresql://svc:Secr3t@Passw0rd@db.test:5432/ita_mcp"
RAW_SLASH = "postgresql://svc:Secr3t/Passw0rd@db.test:5432/ita_mcp"
RAW_QUERY = "postgresql://svc:Secr3t?host=Passw0rd/x@db.test:5432/ita_mcp"
QUERY_AT = "postgresql://db.test:5432?sslmode=require&user=svc&password=Secr3t@Passw0rd"
RAW_HASH = "postgresql://svc:Secr3t#Passw0rd@db.test:5432/ita_mcp"
KEYWORDS = "host=db.test dbname=ita_mcp user=svc password=Secr3tPassw0rd"
SHORT = "host=db.test dbname=ita_mcp user=svc password=pw7"
MALFORMED = "postgresql://svc:Secr3tPassw0rd@db.test:5432/ita_mcp?foo=bar"
MALFORMED_AT = "postgresql://svc:Secr3t@Passw0rd@db.test:5432/ita_mcp?foo=bar"
ESCAPE_NOT_UTF8 = "postgresql://svc:Secr3t%96Passw0rd@db.test:5432/ita_mcp"
# A DATABASE_URL whose bytes are not UTF-8 reaches Python surrogate-escaped.
BYTES_NOT_UTF8 = "postgresql://svc:Secr3t\udc96Passw0rd@db.test:5432/ita_mcp"
PRODUCTION = (
    "postgresql://ita_mcp:Q7xK2mP9vL4nR8tW3yB6cF1hJ5dG0sZa@10.1.2.3:5432/ita_mcp"
    "?sslmode=require&application_name=ita-mcp"
)
QUERY_CREDENTIALS = (
    "postgresql://[::1]:5432,db.test:5433/ita_mcp?user=svc&password=Secr3t%40Passw0rd"
)
QUERY_HOST = "postgresql:///ita_mcp?host=db.test&user=svc&password=Secr3tPassw0rd"
HOST_AND_DATABASE = "Cache enabled: postgres backend (host db.test, database ita_mcp)"
REJECTED = ["percent-encode", "cache disabled"]
INVALID = ["DATABASE_URL is not a valid libpq connection string"]


@pytest.mark.parametrize(
    ("env", "backend", "logged", "echoed", "never"),
    [
        pytest.param(
            {},
            None,
            ["Cache disabled (set DATABASE_URL or CACHE_BACKEND=memory)"],
            [],
            [],
            id="unset",
        ),
        pytest.param(
            {"CACHE_BACKEND": "memory"},
            "memory",
            ["Cache enabled: memory backend"],
            [],
            [],
            id="memory",
        ),
        pytest.param(
            {"DATABASE_URL": ENCODED},
            "postgres",
            [HOST_AND_DATABASE],
            [ENCODED, "Secr3t%40Passw0rd", "Secr3t@Passw0rd"],
            ["Secr3t", "Passw0rd"],
            id="encoded",
        ),
        pytest.param(
            {"DATABASE_URL": PRODUCTION},
            "postgres",
            ["Cache enabled: postgres backend (host 10.1.2.3, database ita_mcp)"],
            [PRODUCTION, "Q7xK2mP9vL4nR8tW3yB6cF1hJ5dG0sZa"],
            [],
            id="production-shape",
        ),
        # Credentials in the query string are compared like userinfo ones.
        pytest.param(
            {"DATABASE_URL": QUERY_CREDENTIALS},
            "postgres",
            ["Cache enabled: postgres backend (host ::1,db.test, database ita_mcp)"],
            [QUERY_CREDENTIALS, "Secr3t%40Passw0rd", "Secr3t@Passw0rd"],
            ["Secr3t", "Passw0rd"],
            id="query-credentials-ipv6-multi-host",
        ),
        pytest.param(
            {"DATABASE_URL": QUERY_HOST},
            "postgres",
            [HOST_AND_DATABASE],
            [QUERY_HOST, "Secr3tPassw0rd"],
            ["Secr3t", "Passw0rd"],
            id="query-host",
        ),
        # Rejected, never handed to libpq: it would read "Passw0rd@db.test" as host...
        pytest.param(
            {"DATABASE_URL": RAW_AT},
            None,
            REJECTED,
            [RAW_AT, "Secr3t@Passw0rd"],
            ["Secr3t", "Passw0rd"],
            id="raw-at",
        ),
        # ...or port "Secr3t" and database "Passw0rd@db.test:5432/ita_mcp"...
        pytest.param(
            {"DATABASE_URL": RAW_SLASH},
            None,
            REJECTED,
            [RAW_SLASH],
            ["Secr3t", "Passw0rd"],
            id="raw-slash",
        ),
        # ...or the option host="Passw0rd/x@db.test:5432/ita_mcp"...
        pytest.param(
            {"DATABASE_URL": RAW_QUERY},
            None,
            REJECTED,
            [RAW_QUERY],
            ["Secr3t", "Passw0rd"],
            id="raw-slash-into-query",
        ),
        # ...or user "db.test", password "5432?sslmode=...", host "Passw0rd"...
        pytest.param(
            {"DATABASE_URL": QUERY_AT},
            None,
            REJECTED,
            [QUERY_AT, "Secr3t@Passw0rd"],
            ["Secr3t", "Passw0rd"],
            id="raw-at-in-query-value",
        ),
        # ...and urllib would not read libpq's user and password.
        pytest.param(
            {"DATABASE_URL": RAW_HASH},
            None,
            REJECTED,
            [RAW_HASH, "Secr3t#Passw0rd"],
            ["Secr3t", "Passw0rd"],
            id="raw-hash",
        ),
        pytest.param(
            {"DATABASE_URL": KEYWORDS},
            "postgres",
            [HOST_AND_DATABASE],
            [KEYWORDS, "Secr3tPassw0rd"],
            ["Secr3t", "Passw0rd"],
            id="keywords",
        ),
        # Too short for log redaction to mask: warned about, never echoed alone.
        pytest.param(
            {"DATABASE_URL": SHORT},
            "postgres",
            ["DATABASE_URL password is under 8 characters", HOST_AND_DATABASE],
            [SHORT],
            ["pw7"],
            id="short-password",
        ),
        pytest.param(
            {"DATABASE_URL": MALFORMED},
            None,
            INVALID,
            [MALFORMED, "Secr3tPassw0rd"],
            ["Secr3t", "Passw0rd"],
            id="malformed",
        ),
        pytest.param(
            {"DATABASE_URL": MALFORMED_AT},
            None,
            INVALID,
            [MALFORMED_AT, "Secr3t@Passw0rd"],
            ["Secr3t", "Passw0rd"],
            id="malformed-with-stray-at",
        ),
        pytest.param(
            {"DATABASE_URL": ESCAPE_NOT_UTF8},
            None,
            INVALID,
            [ESCAPE_NOT_UTF8],
            ["Secr3t", "Passw0rd"],
            id="escape-not-utf8",
        ),
        pytest.param(
            {"DATABASE_URL": BYTES_NOT_UTF8},
            None,
            INVALID,
            [BYTES_NOT_UTF8],
            ["Secr3t", "Passw0rd"],
            id="bytes-not-utf8",
        ),
    ],
)
def test_process_cache_is_built_once_and_never_logs_the_password(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    env: dict[str, str],
    backend: str | None,
    logged: list[str],
    echoed: list[str],
    never: list[str],
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    caplog.set_level(logging.INFO)
    built = cache_module.get_cache()  # must not raise or attempt a connection
    assert cache_module.get_cache() is built  # built once per process
    if backend is None:
        assert built is None
    else:
        assert built is not None
        assert built._backend.name == backend
    for line in logged:
        assert line in caplog.text
    assert ("Cache enabled" in caplog.text) is (backend is not None)
    assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) <= 1
    assert ("password is under" in caplog.text) is (
        "pw7" in env.get("DATABASE_URL", "")
    )
    # The URL and the password, as libpq and as urllib read it, were registered with
    # log redaction before anything could log them: echo them, as a database error
    # would if the cache is usable, else on any logger.
    if echoed and built is not None:
        built._backend._pool = DownPool(f"connection failed: {' '.join(echoed)}")  # type: ignore[attr-defined]
        assert built.get("k", default="d") == "d"
        assert "OperationalError: connection failed: [REDACTED]" in caplog.text
    elif echoed:
        logging.getLogger("ita_mcp.probe").warning("cache at %s", " ".join(echoed))
    for secret in [*echoed, *never]:
        assert secret not in caplog.text


@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        ("SEARCH", None, 3600),
        ("SEARCH", "60", 60),
        ("SEARCH", "0", 0),
        ("SEARCH", "-5", 3600),
        ("SEARCH", "soon", 3600),
        ("MATRIX_KEY", "600", 600),
    ],
    ids=[
        "default",
        "custom",
        "zero-disables",
        "negative-uses-default",
        "not-a-number",
        "matrix-key-custom",
    ],
)
def test_ttls_come_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str | None, expected: int
) -> None:
    defaults = {"SEARCH": 3600, "MATRIX_KEY": 30 * 24 * 3600}
    if value is not None:
        monkeypatch.setenv(f"CACHE_TTL_{name}", value)
    assert cache_module._get_cache_ttl(name, defaults[name]) == expected
    # CacheTTL read the (unset) environment once, at import.
    assert getattr(cache_module.CacheTTL, name) == defaults[name]
