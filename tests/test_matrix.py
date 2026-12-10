"""Library smoke tests: the Matrix client, airline table, cache and key fetch.

Every test runs against the in-memory fake Matrix client (see conftest.py).
"""

from __future__ import annotations

import json

import pytest


def test_airlines_resolve():
    from src.services.airlines import resolve

    assert resolve("LY") == "LY"
    assert resolve("Air France") == "AF"
    assert resolve("klm") == "KL"
    assert resolve("nonexistentairline") is None


def test_cache_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("ITAMX_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("ITAMX_NO_CACHE", raising=False)
    from src.services import cache

    payload = {"some": "request", "n": 1}
    response = {"some": "response"}
    assert cache.get(payload) is None
    cache.put(payload, response)
    assert cache.get(payload) == response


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
        # An error payload already on disk from before error payloads were rejected.
        ("cached_flight_search", None, 1),
    ],
)
def test_matrix_error_payload_is_reported_and_not_cached(
    fake_matrix, monkeypatch, tool, failing_path, cached_entries
):
    from src.services import cache, flights
    from src.services.matrix import MatrixClient

    monkeypatch.delenv("ITAMX_NO_CACHE", raising=False)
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
        params = flights.FlightSearchParams(**common, depart_date="2026-05-18")
        assert flights.execute_flight_search(params)["success"] is True
        (entry,) = cache._cache_dir().glob("*.json")
        doc = json.loads(entry.read_text())
        doc["response"] = MATRIX_ERROR
        entry.write_text(json.dumps(doc))
        result = flights.execute_flight_search(params)
    elif tool == "location_lookup":
        result = flights.execute_location_lookup(flights.LookupParams(query="Tel Aviv"))
    elif tool == "flight_search":
        result = flights.execute_flight_search(
            flights.FlightSearchParams(**common, depart_date="2026-05-18")
        )
    elif tool == "flight_detail":
        result = flights.execute_flight_detail(
            flights.FlightDetailParams(**common, depart_date="2026-05-18")
        )
    else:
        result = flights.execute_date_search(
            flights.DateSearchParams(
                **common, start_date="2026-05-18", end_date="2026-05-19"
            )
        )

    assert result["success"] is False
    assert "cannot sort by price" in result["error"]
    assert cache.stats()["entries"] == cached_entries


def test_client_normalize_cabin():
    from src.services.matrix import _normalize_cabin

    assert _normalize_cabin("PREMIUM_COACH") == "PREMIUM-COACH"
    assert _normalize_cabin("PREMIUM_ECONOMY") == "PREMIUM-COACH"
    assert _normalize_cabin("BUSINESS") == "BUSINESS"
    assert _normalize_cabin("COACH") == "COACH"


def test_keyfetch_env_var(monkeypatch):
    from src.services import keyfetch

    monkeypatch.setenv("ITAMX_API_KEY", "AIzaABCDEFGHIJKLMNOPQRSTUVWXYZ012345678")
    keyfetch.reset_cache()
    assert keyfetch.get_api_key() == "AIzaABCDEFGHIJKLMNOPQRSTUVWXYZ012345678"


def test_keyfetch_rejects_malformed(monkeypatch):
    from src.services import keyfetch

    monkeypatch.setenv("ITAMX_API_KEY", "not-a-real-key")
    keyfetch.reset_cache()
    live_fetches: list[None] = []

    def offline_fetch() -> None:
        live_fetches.append(None)

    # Never contact matrix.itasoftware.com from a test: the live fetch is stubbed
    # to fail, as it would offline.
    monkeypatch.setattr(keyfetch, "_fetch_live", offline_fetch)
    # Falls through env (rejected as malformed) → cache (empty) → live (offline)
    # → the bundled fallback key.
    assert keyfetch.get_api_key() == keyfetch._FALLBACK
    assert live_fetches == [None]
