"""Matrix client, airline table, response cache and Matrix web key resolution.

Every test runs against the in-memory fake Matrix client (see conftest.py); the
cache is the memory backend, or the PostgreSQL backend over a pool that refuses
every connection (no network).
"""

from __future__ import annotations

import pytest

from src.services import cache, flights, keyfetch
from src.services.matrix import MatrixClient, search_key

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


def _search_keys(store) -> list[str]:
    return sorted(k for k in store._backend._data if k.startswith("search:"))


def _count_posts(monkeypatch) -> list[str]:
    posts: list[str] = []
    original = MatrixClient._post_batch

    def post(self, body, path):
        posts.append(path)
        return original(self, body, path)

    monkeypatch.setattr(MatrixClient, "_post_batch", post)
    return posts


@pytest.mark.parametrize(
    ("backend", "ttl", "posts", "cached"),
    [
        ("unset", None, 2, False),
        ("memory", None, 1, True),
        ("memory", 0, 2, False),
        ("down", None, 2, False),
    ],
    ids=["no-cache", "cache-serves-repeat", "ttl-zero", "database-down"],
)
def test_repeated_search_is_served_from_the_cache_when_configured(
    fake_matrix, use_cache, monkeypatch, backend, ttl, posts, cached
):
    harness = use_cache(backend) if backend != "unset" else None
    if ttl is not None:
        monkeypatch.setattr(cache.CacheTTL, "SEARCH", ttl)
    calls = _count_posts(monkeypatch)

    params = flights.FlightSearchParams(**TRIP)
    first = flights.execute_flight_search(params)
    second = flights.execute_flight_search(params)

    assert first["success"] is True, first
    assert second == first
    assert len(calls) == posts
    if backend == "down":
        # One failed connection, then the 30 s backoff skips the database.
        assert harness.pool.attempts == 1
        assert not harness.cache.is_connected()
    elif harness is not None:
        assert len(_search_keys(harness.cache)) == int(cached)
    if cached:
        # Served for CACHE_TTL_SEARCH (3600 s), then gone.
        harness.clock.advance(3599)
        assert flights.execute_flight_search(params) == first
        assert len(calls) == 1
        harness.clock.advance(2)
        assert harness.cache.get(_search_keys(harness.cache)[0]) is None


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
        # An error payload already in the cache (written by anything else) is not served.
        ("cached_flight_search", None, 1),
    ],
)
def test_matrix_error_payload_is_reported_and_not_cached(
    fake_matrix, use_cache, monkeypatch, tool, failing_path, cached_entries
):
    store = use_cache("memory").cache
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
        (key,) = _search_keys(store)
        assert store.set(key, MATRIX_ERROR, ttl=60)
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
    assert len(_search_keys(store)) == cached_entries


def test_client_normalize_cabin():
    from src.services.matrix import _normalize_cabin

    assert _normalize_cabin("PREMIUM_COACH") == "PREMIUM-COACH"
    assert _normalize_cabin("PREMIUM_ECONOMY") == "PREMIUM-COACH"
    assert _normalize_cabin("BUSINESS") == "BUSINESS"
    assert _normalize_cabin("COACH") == "COACH"


def test_search_key_is_stable_and_order_independent():
    a = search_key({"b": 1, "a": [1, 2]})
    assert a == search_key({"a": [1, 2], "b": 1})
    assert a != search_key({"a": [2, 1], "b": 1})
    assert a.startswith("search:")


@pytest.mark.parametrize(
    ("env_key", "cached", "live", "expected", "live_fetches", "stored_after"),
    [
        (ENV_KEY, "unset", LIVE_KEY, ENV_KEY, 0, None),
        ("not-a-real-key", "unset", None, keyfetch._FALLBACK, 1, None),
        (None, "unset", LIVE_KEY, LIVE_KEY, 1, None),
        (None, "stored", LIVE_KEY, STORED_KEY, 0, STORED_KEY),
        (None, "empty", LIVE_KEY, LIVE_KEY, 1, LIVE_KEY),
        (None, "down", LIVE_KEY, LIVE_KEY, 1, None),
        (None, "malformed", LIVE_KEY, LIVE_KEY, 1, LIVE_KEY),
        (None, "corrupt", LIVE_KEY, LIVE_KEY, 1, LIVE_KEY),
        (None, "ttl-zero", LIVE_KEY, LIVE_KEY, 1, None),
    ],
    ids=[
        "env",
        "env-malformed-offline-fallback",
        "memory-only",
        "from-cache",
        "fetched-and-stored",
        "database-down",
        "cached-value-malformed",
        "cached-value-not-json",
        "ttl-zero-not-stored",
    ],
)
def test_matrix_web_key_resolution(
    use_cache, monkeypatch, env_key, cached, live, expected, live_fetches, stored_after
):
    if env_key is None:
        monkeypatch.delenv("MATRIX_API_KEY", raising=False)
    else:
        monkeypatch.setenv("MATRIX_API_KEY", env_key)
    harness = None
    if cached != "unset":
        harness = use_cache("down" if cached == "down" else "memory")
    store = cache.get_cache()
    if cached == "stored":
        store.set(keyfetch.CACHE_KEY, STORED_KEY, ttl=60)
    elif cached == "malformed":
        store.set(keyfetch.CACHE_KEY, "not-a-key", ttl=60)
    elif cached == "corrupt":
        # Stored text that is not JSON: read as a miss, then overwritten.
        store._backend.set(keyfetch.CACHE_KEY, "{not json", 60)
    elif cached == "ttl-zero":
        monkeypatch.setattr(cache.CacheTTL, "MATRIX_KEY", 0)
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
    if harness is not None:
        # Only a real database failure starts the backoff (a skipped store does not).
        assert store.is_connected() is (cached != "down")
        if cached == "down":
            # The failed read started the backoff, so the store was never attempted.
            assert harness.pool.attempts == 1
        assert store.get(keyfetch.CACHE_KEY) == stored_after
        if stored_after == LIVE_KEY:
            # Kept for CACHE_TTL_MATRIX_KEY (30 days), then gone.
            harness.clock.advance(30 * 24 * 3600 - 1)
            assert store.get(keyfetch.CACHE_KEY) == LIVE_KEY
            harness.clock.advance(2)
            assert store.get(keyfetch.CACHE_KEY) is None
