"""The optional Redis cache: configuration, JSON round trip, and fail-open behaviour."""

from __future__ import annotations

import logging

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from src.services import cache
from tests.conftest import REDIS_PASSWORD


@pytest.mark.parametrize(
    ("url", "enabled", "logged"),
    [
        (None, False, None),
        ("", False, None),
        ("not a url", False, "not a valid Redis URL"),
        (
            f"redis://:{REDIS_PASSWORD}@redis.test:6379/0",
            True,
            "redis://redis.test:6379",
        ),
        # Too short for log redaction to mask: warned about, never echoed.
        ("redis://:pw7@redis.test:6379/0", True, "REDIS_URL password is under 8"),
    ],
    ids=["unset", "empty", "invalid", "valid", "short-password"],
)
def test_cache_is_built_only_from_a_valid_redis_url(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    url: str | None,
    enabled: bool,
    logged: str | None,
) -> None:
    if url is not None:
        monkeypatch.setenv("REDIS_URL", url)
    caplog.set_level(logging.INFO)
    built = cache.get_cache()
    assert (built is not None) is enabled
    assert cache.get_cache() is built  # built once per process
    if logged:
        assert logged in caplog.text
    assert ("password is under" in caplog.text) is (url is not None and "pw7" in url)
    assert REDIS_PASSWORD not in caplog.text
    assert "pw7" not in caplog.text


@pytest.mark.parametrize(
    ("prefix", "expected_key"),
    [(None, "ita-mcp:thing"), ("fleet:ita:", "fleet:ita:thing")],
    ids=["default-prefix", "custom-prefix"],
)
def test_values_round_trip_as_json_with_prefix_and_ttl(
    monkeypatch: pytest.MonkeyPatch,
    redis_server: object,
    prefix: str | None,
    expected_key: str,
) -> None:
    if prefix is not None:
        monkeypatch.setenv("CACHE_KEY_PREFIX", prefix)
    store = cache.get_cache()
    assert store is not None
    value = {"price": "USD1.00", "n": [1, 2]}
    assert store.get("thing") is None
    assert store.set("thing", value, ttl=120) is True
    assert store.get("thing") == value
    raw = store.client
    assert raw.get(expected_key) == '{"price":"USD1.00","n":[1,2]}'
    assert 0 < raw.ttl(expected_key) <= 120
    # A non-positive TTL means "do not store": skipped without a Redis call or backoff.
    for ttl in (0, -1):
        assert store.set("other", value, ttl=ttl) is False
    assert raw.exists(expected_key.replace("thing", "other")) == 0
    assert store.get("thing") == value


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, (3600, 30 * 24 * 3600)),
        ({"CACHE_TTL_SEARCH": "60", "CACHE_TTL_MATRIX_KEY": "600"}, (60, 600)),
        ({"CACHE_TTL_SEARCH": "0"}, (0, 30 * 24 * 3600)),
        ({"CACHE_TTL_SEARCH": "-5", "CACHE_TTL_MATRIX_KEY": "soon"}, (3600, 2592000)),
    ],
    ids=["defaults", "custom", "zero-disables-search-caching", "invalid-uses-default"],
)
def test_ttls_come_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], expected: tuple[int, int]
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert (cache.search_ttl(), cache.matrix_key_ttl()) == expected


@pytest.mark.parametrize(
    "operation",
    [
        lambda store: store.get("thing"),
        lambda store: store.set("thing", {"a": 1}, ttl=60),
    ],
    ids=["get", "set"],
)
def test_redis_errors_never_raise_and_back_off(
    redis_server: object,
    caplog: pytest.LogCaptureFixture,
    operation: object,
) -> None:
    clock = [1000.0]
    store = cache.get_cache()
    assert store is not None
    store._clock = lambda: clock[0]
    calls: list[str] = []
    real_execute = store.client.execute_command

    def failing(*args: object, **kwargs: object) -> object:
        calls.append(str(args[0]))
        raise RedisConnectionError(
            f"Error connecting to redis://:{REDIS_PASSWORD}@redis.test:6379"
        )

    store.client.execute_command = failing  # type: ignore[method-assign]
    with caplog.at_level(logging.WARNING):
        assert operation(store) in (None, False)  # type: ignore[operator]
        assert operation(store) in (None, False)  # type: ignore[operator]
    # One Redis call, then the 30 s backoff skips Redis without another warning.
    assert len(calls) == 1
    assert caplog.text.count("Redis cache") == 1
    assert "ConnectionError" in caplog.text
    assert REDIS_PASSWORD not in caplog.text
    # After the backoff the cache tries Redis again and recovers.
    clock[0] += 31
    store.client.execute_command = real_execute  # type: ignore[method-assign]
    assert store.set("thing", {"a": 1}, ttl=60) is True
    assert store.get("thing") == {"a": 1}


def test_unreadable_cached_value_is_a_miss(redis_server: object) -> None:
    store = cache.get_cache()
    assert store is not None
    store.client.set("ita-mcp:thing", "{not json")
    assert store.get("thing") is None


def test_search_key_is_stable_and_order_independent() -> None:
    a = cache.search_key({"b": 1, "a": [1, 2]})
    assert a == cache.search_key({"a": [1, 2], "b": 1})
    assert a != cache.search_key({"a": [2, 1], "b": 1})
    assert a.startswith("search:")
