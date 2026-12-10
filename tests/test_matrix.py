"""Matrix client, airline table, Redis response cache and Matrix web key resolution.

Every test runs against the in-memory fake Matrix client (see conftest.py); Redis is
an in-process fakeredis server.
"""

from __future__ import annotations

import json

import pytest

from src.services import cache, flights, keyfetch
from src.services.matrix import MatrixClient

TRIP = {"source": "TLV", "destination": "SFO", "depart_date": "2026-05-18"}
ENV_KEY = "AIzaABCDEFGHIJKLMNOPQRSTUVWXYZ012345678"
LIVE_KEY = "AIzaLiveLiveLiveLiveLiveLiveLiveLive000"
STORED_KEY = "AIzaStoredStoredStoredStoredStoredSto00"


def test_airlines_resolve():
    from src.services.airlines import resolve

    assert resolve("LY") == "LY"
    assert resolve("Air France") == "AF"
    assert resolve("klm") == "KL"
    assert resolve("nonexistentairline") is None


@pytest.mark.parametrize(
    ("query", "limit", "first", "count"),
    [
        ("AF", 5, "AF", None),  # exact IATA ranks first
        ("Air France", 5, "AF", None),  # exact name
        ("DLH", 5, "LH", None),  # exact ICAO
        ("lufthansa", 1, "LH", 1),  # name prefix, limited
        ("zzzz-no-such-airline", 5, None, 0),
        (None, 3, None, 3),  # no query lists the table
    ],
    ids=["iata", "name", "icao", "prefix-limit", "no-match", "list"],
)
def test_airline_lookup_ranks_and_limits(query, limit, first, count):
    result = flights.execute_airline_lookup(
        flights.AirlineLookupParams(query=query, limit=limit)
    )
    assert result["success"] is True
    assert result["count"] == len(result["airlines"]) <= limit
    if first is not None:
        assert result["airlines"][0]["iata"] == first
    if count is not None:
        assert result["count"] == count


def _search_keys(server) -> list[str]:
    import fakeredis

    return sorted(fakeredis.FakeRedis(server=server).keys("ita-mcp:search:*"))


def _count_posts(monkeypatch) -> list[str]:
    posts: list[str] = []
    original = MatrixClient._post_batch

    def post(self, body, path):
        posts.append(path)
        return original(self, body, path)

    monkeypatch.setattr(MatrixClient, "_post_batch", post)
    return posts


@pytest.mark.parametrize(
    ("redis", "ttl_env", "posts", "cached"),
    [
        ("unset", None, 2, False),
        ("up", None, 1, True),
        ("up", "0", 2, False),
        ("down", None, 2, False),
    ],
    ids=["no-redis-no-cache", "redis-serves-repeat", "ttl-zero", "redis-down"],
)
def test_repeated_search_is_served_from_redis_when_configured(
    request, fake_matrix, monkeypatch, redis, ttl_env, posts, cached
):
    server = request.getfixturevalue("redis_server") if redis != "unset" else None
    if ttl_env is not None:
        monkeypatch.setenv("CACHE_TTL_SEARCH", ttl_env)
    calls = _count_posts(monkeypatch)
    if redis == "down":
        server.connected = False

    params = flights.FlightSearchParams(**TRIP)
    first = flights.execute_flight_search(params)
    second = flights.execute_flight_search(params)

    assert first["success"] is True, first
    assert second == first
    assert len(calls) == posts
    if server is not None:
        server.connected = True
        keys = _search_keys(server)
        assert bool(keys) is cached
        if cached:
            ttl = cache.get_cache().client.ttl(keys[0])
            assert 3500 < ttl <= 3600


MATRIX_ERROR = {
    "error": {
        "message": 'Input error for "solutionList": cannot sort by price.',
        "type": "input",
    },
    "id": "errReq",
}


@pytest.mark.parametrize(
    ("tool", "failing_path", "cached_entries"),
    [
        ("flight_search", "/v1/search", 0),
        ("flight_detail", "/v1/summarize", 1),  # the successful search is cached
        ("date_search", "/v1/search", 0),
        ("location_lookup", "locationTypes", 0),
        # An error payload already in Redis (written by anything else) is not served.
        ("cached_flight_search", None, 1),
    ],
)
def test_matrix_error_payload_is_reported_and_not_cached(
    fake_matrix, redis_server, monkeypatch, tool, failing_path, cached_entries
):
    original_post = MatrixClient._post_batch
    original_get = MatrixClient._get_batch

    def post(self, body, path):
        if path == failing_path:
            return MATRIX_ERROR
        return original_post(self, body, path)

    def get(self, path):
        if failing_path and failing_path in path:
            return MATRIX_ERROR
        return original_get(self, path)

    monkeypatch.setattr(MatrixClient, "_post_batch", post)
    monkeypatch.setattr(MatrixClient, "_get_batch", get)

    common = {"source": "TLV", "destination": "SFO"}
    if tool == "cached_flight_search":
        params = flights.FlightSearchParams(**TRIP)
        assert flights.execute_flight_search(params)["success"] is True
        (key,) = _search_keys(redis_server)
        cache.get_cache().client.set(key, json.dumps(MATRIX_ERROR))
        result = flights.execute_flight_search(params)
    elif tool == "location_lookup":
        result = flights.execute_location_lookup(flights.LookupParams(query="Tel Aviv"))
    elif tool == "flight_search":
        result = flights.execute_flight_search(flights.FlightSearchParams(**TRIP))
    elif tool == "flight_detail":
        result = flights.execute_flight_detail(flights.FlightDetailParams(**TRIP))
    else:
        result = flights.execute_date_search(
            flights.DateSearchParams(
                **common, start_date="2026-05-18", end_date="2026-05-19"
            )
        )

    assert result["success"] is False
    assert "cannot sort by price" in result["error"]
    assert len(_search_keys(redis_server)) == cached_entries


def test_client_normalize_cabin():
    from src.services.matrix import _normalize_cabin

    assert _normalize_cabin("PREMIUM_COACH") == "PREMIUM-COACH"
    assert _normalize_cabin("PREMIUM_ECONOMY") == "PREMIUM-COACH"
    assert _normalize_cabin("BUSINESS") == "BUSINESS"
    assert _normalize_cabin("COACH") == "COACH"


@pytest.mark.parametrize(
    ("env_key", "redis", "live", "expected", "live_fetches", "stored_after"),
    [
        (ENV_KEY, "unset", LIVE_KEY, ENV_KEY, 0, None),
        ("not-a-real-key", "unset", None, keyfetch._FALLBACK, 1, None),
        (None, "unset", LIVE_KEY, LIVE_KEY, 1, None),
        (None, "stored", LIVE_KEY, STORED_KEY, 0, STORED_KEY),
        (None, "empty", LIVE_KEY, LIVE_KEY, 1, LIVE_KEY),
        (None, "down", LIVE_KEY, LIVE_KEY, 1, None),
        (None, "malformed", LIVE_KEY, LIVE_KEY, 1, LIVE_KEY),
        (None, "ttl-zero", LIVE_KEY, LIVE_KEY, 1, None),
    ],
    ids=[
        "env",
        "env-malformed-offline-fallback",
        "memory-only",
        "from-redis",
        "fetched-and-stored",
        "redis-down",
        "redis-value-malformed",
        "ttl-zero-not-stored",
    ],
)
def test_matrix_web_key_resolution(
    request, monkeypatch, env_key, redis, live, expected, live_fetches, stored_after
):
    if env_key is None:
        monkeypatch.delenv("MATRIX_API_KEY", raising=False)
    else:
        monkeypatch.setenv("MATRIX_API_KEY", env_key)
    server = request.getfixturevalue("redis_server") if redis != "unset" else None
    store = cache.get_cache()
    if redis == "stored":
        store.set(keyfetch.CACHE_KEY, STORED_KEY, ttl=60)
    elif redis == "malformed":
        store.set(keyfetch.CACHE_KEY, "not-a-key", ttl=60)
    elif redis == "down":
        server.connected = False
    elif redis == "ttl-zero":
        monkeypatch.setenv("CACHE_TTL_MATRIX_KEY", "0")
    fetches: list[None] = []

    def fetch_live():
        # Never contact matrix.itasoftware.com from a test.
        fetches.append(None)
        return live

    monkeypatch.setattr(keyfetch, "_fetch_live", fetch_live)

    # Resolved once per process: the second call is served from memory.
    assert keyfetch.get_api_key() == expected
    assert keyfetch.get_api_key() == expected
    assert len(fetches) == live_fetches
    if server is not None:
        server.connected = True
        # Only a real Redis failure starts the backoff (a skipped store does not).
        assert (store._down_until > 0) is (redis == "down")
        assert store.get(keyfetch.CACHE_KEY) == stored_after
        if stored_after == LIVE_KEY:
            ttl = store.client.ttl(f"ita-mcp:{keyfetch.CACHE_KEY}")
            assert 30 * 24 * 3600 - 100 < ttl <= 30 * 24 * 3600
