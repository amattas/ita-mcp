"""Shared pytest fixtures for the ITA Matrix MCP tests.

The whole suite hits a fake Matrix client — never the live API. We patch
`src.services.matrix.MatrixClient._post_batch` and `MatrixClient._get_batch` to
return canned JSON shaped like real responses.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import psycopg
import pytest

# Minimal but realistic Matrix /v1/search response — one solution, round-trip.
SEARCH_RESPONSE = {
    "id": "fakeReq",
    "session": "fakeSess",
    "solutionSet": "fakeSolSet",
    "solutionCount": 1,
    "solutionList": {
        "pages": {"count": 1, "current": 1},
        "solutions": [
            {
                "ext": {"price": "USD500.00", "totalPrice": "USD500.00"},
                "displayTotal": "USD500.00",
                "id": "sol001",
                "passengerCount": 1,
                "itinerary": {
                    "ext": {"dominantCarrier": {"code": "LY", "shortName": "El Al"}},
                    "carriers": [{"code": "LY", "shortName": "El Al"}],
                    "singleCarrier": {"code": "LY", "shortName": "El Al"},
                    "distance": {"units": "MI", "value": 7000},
                    "slices": [
                        {
                            "origin": {"code": "TLV", "name": "Tel Aviv"},
                            "destination": {"code": "SFO", "name": "San Francisco"},
                            "departure": "2026-05-18T01:05+03:00",
                            "arrival": "2026-05-18T10:53-07:00",
                            "duration": 978,
                            "flights": ["LY5", "LY4556"],
                            "cabins": ["COACH"],
                        },
                        {
                            "origin": {"code": "SFO", "name": "San Francisco"},
                            "destination": {"code": "TLV", "name": "Tel Aviv"},
                            "departure": "2026-05-24T22:30-07:00",
                            "arrival": "2026-05-26T06:50+03:00",
                            "duration": 955,
                            "flights": ["LY4438", "LY10"],
                            "cabins": ["COACH"],
                        },
                    ],
                },
                "pricings": [
                    {"ext": {"pax": {"adults": 1}}, "displayPrice": "USD500.00"}
                ],
            }
        ],
    },
    "carrierStopMatrix": {
        "columns": [{"label": {"code": "LY", "shortName": "El Al"}}],
        "rows": [
            {
                "label": 1,
                "cells": [{"minPrice": "USD500.00", "minPriceInGrid": True}],
            }
        ],
    },
}

# /v1/summarize bookingDetails response — matches the search solution sol001.
DETAIL_RESPONSE = {
    "id": "fakeReq2",
    "session": "fakeSess",
    "solutionSet": "fakeSolSet",
    "solutionCount": 1,
    "bookingDetails": {
        "id": "sol001",
        "displayTotal": "USD500.00",
        "passengerCount": 1,
        "ext": {"totalPrice": "USD500.00"},
        "itinerary": {
            "distance": {"units": "MI", "value": 7000},
            "slices": [
                {
                    "origin": {"code": "TLV"},
                    "destination": {"code": "SFO"},
                    "departure": "2026-05-18T01:05+03:00",
                    "arrival": "2026-05-18T10:53-07:00",
                    "stopCount": 1,
                    "segments": [
                        {
                            "carrier": {"code": "LY"},
                            "flight": {"number": 5},
                            "origin": {"code": "TLV"},
                            "destination": {"code": "LAX"},
                            "departure": "2026-05-18T01:05+03:00",
                            "arrival": "2026-05-18T06:00-07:00",
                            "duration": 895,
                            "bookingInfos": [{"bookingCode": "S", "cabin": "COACH"}],
                            "legs": [{"aircraft": {"shortName": "Boeing 787"}}],
                        },
                        {
                            "carrier": {"code": "LY"},
                            "flight": {"number": 4556},
                            "origin": {"code": "LAX"},
                            "destination": {"code": "SFO"},
                            "departure": "2026-05-18T09:30-07:00",
                            "arrival": "2026-05-18T10:53-07:00",
                            "duration": 83,
                            "bookingInfos": [{"bookingCode": "Y", "cabin": "COACH"}],
                            "legs": [{"aircraft": {"shortName": "Boeing 737"}}],
                        },
                    ],
                },
                {
                    "origin": {"code": "SFO"},
                    "destination": {"code": "TLV"},
                    "departure": "2026-05-24T22:30-07:00",
                    "arrival": "2026-05-26T06:50+03:00",
                    "stopCount": 1,
                    "segments": [
                        {
                            "carrier": {"code": "LY"},
                            "flight": {"number": 4438},
                            "origin": {"code": "SFO"},
                            "destination": {"code": "JFK"},
                            "departure": "2026-05-24T22:30-07:00",
                            "arrival": "2026-05-25T07:05-04:00",
                            "duration": 335,
                            "bookingInfos": [{"bookingCode": "Y", "cabin": "COACH"}],
                            "legs": [{"aircraft": {"shortName": "Boeing 767"}}],
                        },
                        {
                            "carrier": {"code": "LY"},
                            "flight": {"number": 10},
                            "origin": {"code": "JFK"},
                            "destination": {"code": "TLV"},
                            "departure": "2026-05-25T13:30-04:00",
                            "arrival": "2026-05-26T06:50+03:00",
                            "duration": 620,
                            "bookingInfos": [{"bookingCode": "Y", "cabin": "COACH"}],
                            "legs": [{"aircraft": {"shortName": "Boeing 787"}}],
                        },
                    ],
                },
            ],
        },
        "pricings": [{"ext": {"pax": {"adults": 1}}, "displayPrice": "USD500.00"}],
    },
}

LOCATIONS_RESPONSE = {
    "locations": [
        {
            "code": "TLV",
            "type": "airport",
            "displayName": "Tel Aviv-Yafo Ben Gurion International, Israel (TLV)",
            "cityCode": "TLV",
            "cityName": "Tel Aviv-Yafo",
            "latLng": {"latitude": 32.0, "longitude": 34.9},
        }
    ]
}


@pytest.fixture(autouse=True)
def fresh_log_redaction(monkeypatch):
    """Each test starts with a filter that knows no secret, installed nowhere.

    The filter and the record factory are process-global; without this a secret
    registered by an earlier test (an MCP key, a DATABASE_URL password) would keep
    redacting and hide a missing installation in a later one.
    """
    from src import log_redaction

    monkeypatch.setattr(
        log_redaction, "_redacting_filter", log_redaction._SecretRedactingFilter()
    )
    factory = logging.getLogRecordFactory()
    assert not isinstance(factory, log_redaction._RedactingRecordFactory)
    yield
    logging.setLogRecordFactory(factory)


DATABASE_PASSWORD = "db-test-password-0123"
# Never connected to: tests that set it only build the (lazy) PostgreSQL backend.
DATABASE_URL = (
    f"postgresql://ita_mcp:{DATABASE_PASSWORD}@db.test:5432/ita_mcp?sslmode=require"
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class DownPool:
    """Stands in for the psycopg pool of a database that refuses every connection.

    ``message`` is the error's text, as libpq would word it.
    """

    def __init__(self, message: str = "connection refused") -> None:
        self.attempts = 0
        self.message = message

    def open(self, wait: bool = False) -> None:
        pass

    def connection(self) -> Any:
        self.attempts += 1
        raise psycopg.OperationalError(self.message)

    def close(self) -> None:
        pass


@dataclass
class CacheHarness:
    cache: Any
    clock: FakeClock
    pool: DownPool | None = None


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch):
    """Per-test isolation: no cache unless a test asks, and a fake web key."""
    from src.services import cache, keyfetch

    for name in ("DATABASE_URL", "CACHE_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    # Provide a syntactically-valid fake key so keyfetch never tries the live
    # fetch during tests. Matches the AIza<35> regex.
    monkeypatch.setenv("MATRIX_API_KEY", "AIzaTestTestTestTestTestTestTestTest000")
    # Reset the process-wide cache and key memo from prior tests
    cache.reset_cache()
    keyfetch.reset_cache()
    yield
    cache.reset_cache()


@pytest.fixture
def use_cache(monkeypatch):
    """Install a process-wide cache: ``use_cache("memory")`` or ``use_cache("down")``.

    "memory" is a memory backend on a FakeClock; "down" is the PostgreSQL backend
    over a pool that refuses every connection (no network), so the cache backs off.
    """
    from src.services import cache

    def install(kind: str) -> CacheHarness:
        clock = FakeClock()
        if kind == "memory":
            harness = CacheHarness(cache.Cache(cache.MemoryBackend(clock=clock)), clock)
        else:
            backend = cache.PostgresBackend(
                "postgresql://u@127.0.0.1:1/db", clock=clock
            )
            pool = DownPool()
            backend._pool = pool
            harness = CacheHarness(cache.Cache(backend), clock, pool)
        monkeypatch.setattr(cache, "_cache", harness.cache)
        monkeypatch.setattr(cache, "_loaded", True)
        return harness

    return install


@pytest.fixture
def fake_matrix(monkeypatch):
    """Patch MatrixClient internals to return canned responses."""
    from src.services.matrix import MatrixClient

    def fake_post(self, body, path):
        if path.endswith("/v1/search"):
            return SEARCH_RESPONSE
        if path.endswith("/v1/summarize"):
            return DETAIL_RESPONSE
        raise AssertionError(f"unexpected path: {path}")

    def fake_get(self, path):
        if "locationTypes" in path:
            return LOCATIONS_RESPONSE
        raise AssertionError(f"unexpected GET path: {path}")

    monkeypatch.setattr(MatrixClient, "_post_batch", fake_post)
    monkeypatch.setattr(MatrixClient, "_get_batch", fake_get)
