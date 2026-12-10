"""MCP tool-layer tests: arguments flow through the registered tools into the Matrix request.

Each test calls the tool through ``mcp.call_tool`` so the published JSON schema, argument
validation and the tool-to-params wiring are all exercised, with the Matrix client faked.
"""

from __future__ import annotations

import asyncio
import functools
import json

import pytest

from src import server
from src.services.matrix import _wire_sort
from tests.test_flights import FakeMatrixClient, _two_solution_response

MATRIX_TOOLS = {
    "search_flights",
    "show_flight_details",
    "search_dates",
    "search_multi_city",
    "search_locations",
}
# Parameters whose description is intentionally tool-specific.
PER_TOOL_PARAMETERS = {"sort", "limit", "query"}
ALL_PAX = {
    "seniors": 1,
    "youths": 1,
    "children": 1,
    "infants_in_seat": 1,
    "infants_in_lap": 1,
}
ALL_PAX_PAYLOAD = {
    "adults": 1,
    "seniors": 1,
    "youths": 1,
    "children": 1,
    "infantsInSeat": 1,
    "infantsInLap": 1,
}


def _call(name: str, arguments: dict) -> dict:
    return asyncio.run(server.mcp.call_tool(name, arguments)).structured_content


def _route_tools_to(monkeypatch, client_cls) -> list[FakeMatrixClient]:
    """Route every Matrix-backed tool to `client_cls`; return the clients created."""
    created: list[FakeMatrixClient] = []

    def factory():
        client = client_cls()
        created.append(client)
        return client

    for name in (
        "execute_flight_search",
        "execute_flight_detail",
        "execute_date_search",
        "execute_multi_city_search",
    ):
        original = getattr(server, name)
        monkeypatch.setattr(
            server, name, functools.partial(original, client_factory=factory)
        )
    return created


@pytest.fixture
def clients(monkeypatch):
    """Route every Matrix-backed tool to a recording fake client; return the clients."""

    class TwoSolutionClient(FakeMatrixClient):
        def search(self, slices, *, pax, **kwargs):
            super().search(slices, pax=pax, **kwargs)
            return _two_solution_response(slices[0].date[:8] + "02")

    return _route_tools_to(monkeypatch, TwoSolutionClient)


ROUND_TRIP = {
    "source": "src",
    "destination": "dst",
    "depart_date": "2099-01-01",
    "return_date": "2099-01-08",
}


@pytest.mark.parametrize(
    ("tool", "arguments", "expected_slices"),
    [
        pytest.param(
            "search_flights",
            {
                **ROUND_TRIP,
                "booking_codes": ["y", "B"],
                "airlines": ["ZZ"],
                "outbound_routing": "ZZ+ HUB ZZ+",
                "return_time": "18-24",
            },
            [
                {"commandLine": "f bc=Y|B", "routeLanguage": "ZZ+ HUB ZZ+"},
                {
                    "commandLine": "f bc=Y|B",
                    "routeLanguage": "ZZ+",
                    "timeRanges": [{"min": "18:00", "max": "24:00"}],
                },
            ],
            id="search_flights",
        ),
        pytest.param(
            "show_flight_details",
            {
                **ROUND_TRIP,
                "booking_codes": ["y", "B"],
                "via": "hub",
                # Whitespace-only routing is no routing: the slice falls back to via.
                "outbound_routing": "  ",
                "return_routing": "N",
                "return_time": "18-24",
            },
            [
                {"commandLine": "f bc=Y|B", "routeLanguage": "HUB"},
                {
                    "commandLine": "f bc=Y|B",
                    "routeLanguage": "N",
                    "timeRanges": [{"min": "18:00", "max": "24:00"}],
                },
            ],
            id="show_flight_details",
        ),
        pytest.param(
            "search_dates",
            {
                "source": "src",
                "destination": "dst",
                "start_date": "2099-01-01",
                "end_date": "2099-01-01",
                "duration_days": 7,
                # Case, padding and blank entries are tolerated (booking-code normalisation).
                "booking_codes": ["y", " b ", ""],
                "return_time": "18-24",
            },
            [
                {"commandLine": "f bc=Y|B", "date": "2099-01-01"},
                {
                    "commandLine": "f bc=Y|B",
                    "date": "2099-01-08",
                    "timeRanges": [{"min": "18:00", "max": "24:00"}],
                },
            ],
            id="search_dates",
        ),
        pytest.param(
            "search_multi_city",
            {
                "legs": [
                    {"origin": "src", "destination": "hub", "date": "2099-01-01"},
                    {"origin": "hub", "destination": "dst", "date": "2099-01-05"},
                    {"origin": "dst", "destination": "src", "date": "2099-01-09"},
                ],
                "airlines": ["ZZ"],
            },
            [
                {"origins": ["SRC"], "destinations": ["HUB"], "routeLanguage": "ZZ+"},
                {"origins": ["HUB"], "destinations": ["DST"], "routeLanguage": "ZZ+"},
                {
                    "origins": ["DST"],
                    "destinations": ["SRC"],
                    "date": "2099-01-09",
                    "routeLanguage": "ZZ+",
                },
            ],
            id="search_multi_city",
        ),
    ],
)
def test_tool_arguments_reach_matrix_request(clients, tool, arguments, expected_slices):
    result = _call(tool, {**arguments, **ALL_PAX, "cabin": "business"})

    assert result["success"] is True, result
    call = clients[0].search_calls[0]
    payloads = [slice_.to_payload() for slice_ in call["slices"]]
    assert len(payloads) == len(expected_slices)
    for payload, expected in zip(payloads, expected_slices, strict=True):
        assert {key: payload.get(key) for key in expected} == expected
    assert call["pax"].to_payload() == ALL_PAX_PAYLOAD
    assert call["kwargs"]["cabin"] == "BUSINESS"


@pytest.mark.parametrize(
    ("tool", "arguments", "picked"),
    [
        ("search_flights", {}, lambda result: [s["id"] for s in result["solutions"]]),
        ("show_flight_details", {"rank": 1}, lambda result: [result["solution"]["id"]]),
    ],
    ids=["search_flights", "show_flight_details"],
)
def test_max_duration_hours_filters_before_limit_and_rank(
    clients, tool, arguments, picked
):
    # Matrix returns the cheap 10h itinerary first; a 2h cap leaves only the short one,
    # so the page is widened beyond `limit`/`rank` before filtering.
    result = _call(
        tool,
        (
            {**ROUND_TRIP, **arguments, "max_duration_hours": 2, "limit": 1}
            if tool == "search_flights"
            else {**ROUND_TRIP, **arguments, "max_duration_hours": 2}
        ),
    )

    assert result["success"] is True, result
    assert picked(result) == ["short"]
    assert clients[0].search_calls[0]["kwargs"]["page_size"] == 100


POOL_SIZE = 150


def _pool_solution(index: int) -> dict:
    """Solution `index` of a fake Matrix result set; `index` is its price rank.

    Departures run backwards and arrivals and durations are scrambled (37 and 53 are
    coprime with POOL_SIZE, so neither has ties), so any local re-sort or filter picks
    differently from a different page.
    """
    depart = 300 + (POOL_SIZE - index) * 3
    arrive = 600 + (index * 37) % POOL_SIZE * 4

    def at(minutes: int) -> str:
        return f"2099-01-01T{minutes // 60:02d}:{minutes % 60:02d}"

    return {
        "id": f"s{index:03d}",
        "displayTotal": f"USD{100 + index}.00",
        "itinerary": {
            "carriers": [{"code": "ZZ"}],
            "slices": [
                {
                    "origin": {"code": "SRC"},
                    "destination": {"code": "DST"},
                    "departure": at(depart),
                    "arrival": at(arrive),
                    "flights": ["ZZ1"],
                    "cabins": ["COACH"],
                    "duration": 60 + (index * 53) % POOL_SIZE,
                }
            ],
        },
    }


class MatrixPageClient(FakeMatrixClient):
    """Pages like Matrix: its own order (shortest first for the duration wire sort,
    otherwise cheapest first), truncated to the requested page size."""

    def search(self, slices, *, pax, **kwargs):
        super().search(slices, pax=pax, **kwargs)
        pool = [_pool_solution(index) for index in range(POOL_SIZE)]
        if _wire_sort(kwargs["sorts"]) == "duration":
            pool.sort(
                key=lambda solution: solution["itinerary"]["slices"][0]["duration"]
            )
        return {
            "solutionCount": POOL_SIZE,
            "solutionSet": "set",
            "session": "session",
            "solutionList": {"solutions": pool[: kwargs["page_size"]]},
        }


@pytest.mark.parametrize("limit", [10, 60, 100])
@pytest.mark.parametrize("max_duration_hours", [None, 2], ids=["unfiltered", "max2h"])
@pytest.mark.parametrize(
    "sort", ["price", "default", "duration", "departureTime", "arrivalTime"]
)
def test_detail_rank_is_the_search_position_for_every_limit(
    monkeypatch, sort, max_duration_hours, limit
):
    _route_tools_to(monkeypatch, MatrixPageClient)
    arguments = {
        "source": "SRC",
        "destination": "DST",
        "depart_date": "2099-01-01",
        "sort": sort,
    }
    if max_duration_hours is not None:
        arguments["max_duration_hours"] = max_duration_hours

    searched = _call("search_flights", {**arguments, "limit": limit})
    assert searched["success"] is True, searched
    solutions = searched["solutions"]
    assert solutions

    count = len(solutions)
    for rank in sorted({1, 2, count // 2, count - 1, count} - {0}):
        detail = _call("show_flight_details", {**arguments, "rank": rank})
        assert detail["success"] is True, detail
        assert detail["solution"] == solutions[rank - 1], (sort, limit, rank)


def test_multi_city_returns_search_flights_shape(clients):
    result = _call(
        "search_multi_city",
        {
            "legs": [
                {"origin": "SRC", "destination": "HUB", "date": "2099-01-01"},
                {"origin": "HUB", "destination": "DST", "date": "2099-01-05"},
            ],
            "sort": "duration",
            "limit": 1,
        },
    )

    assert result == {
        "success": True,
        "trip_type": "MULTI_CITY",
        "count": 1,
        "total_count": 1,
        "solutions": [result["solutions"][0]],
    }
    assert result["solutions"][0]["id"] == "short"
    assert clients[0].search_calls[0]["kwargs"]["sorts"] == "duration"


def _airline_search_fails(monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("airline table unreadable")

    monkeypatch.setattr("src.services.flights.airline_db.search", boom)


def _legs(*dates: str) -> list[dict]:
    return [
        {"origin": f"A{index}", "destination": f"A{index + 1}", "date": date}
        for index, date in enumerate(dates)
    ]


MULTI_CITY_FAILURE = {"trip_type": "MULTI_CITY", "count": 0, "solutions": []}
FLIGHT_FAILURE = {"trip_type": "ROUND_TRIP", "count": 0, "solutions": []}
DATES = {
    "source": "SRC",
    "destination": "DST",
    "start_date": "2099-01-01",
    "end_date": "2099-01-03",
}


@pytest.mark.parametrize(
    ("tool", "arguments", "error_part", "expected"),
    [
        pytest.param(
            "search_airlines",
            {"query": "lufthansa"},
            "airline table unreadable",
            {"count": 0, "airlines": []},
            id="search_airlines-internal-error",
        ),
        pytest.param(
            "search_multi_city",
            {"legs": _legs("2099-13-01", "2099-01-05")},
            "YYYY-MM-DD",
            MULTI_CITY_FAILURE,
            id="multi_city-bad-date",
        ),
        pytest.param(
            "search_multi_city",
            {"legs": _legs("2099-01-05", "2099-01-05", "2099-01-04")},
            "leg 3",
            MULTI_CITY_FAILURE,
            id="multi_city-date-goes-backwards",
        ),
        pytest.param(
            "search_multi_city",
            {"legs": _legs("2099-01-01", "2099-01-05"), "infants_in_lap": 2},
            "lap infants",
            MULTI_CITY_FAILURE,
            id="multi_city-lap-infants",
        ),
        # Booking codes reach Matrix's command line: one ASCII letter each, nothing else.
        *(
            pytest.param(
                "search_flights",
                {**ROUND_TRIP, "booking_codes": ["Y", code]},
                "booking code",
                FLIGHT_FAILURE,
                id=f"search_flights-booking-code-{label}",
            )
            for label, code in [
                ("command", "Y f bc=X"),
                ("separator", "Y;Z"),
                ("alternation", "Y|Z"),
                ("two-letters", "YB"),
                ("digit", "1"),
                ("non-ascii", "Ü"),
            ]
        ),
        pytest.param(
            "show_flight_details",
            {**ROUND_TRIP, "booking_codes": ["Y\nZ"]},
            "booking code",
            {"trip_type": "ROUND_TRIP", "rank": 1, "detail": {"slices": []}},
            id="show_flight_details-booking-code",
        ),
        pytest.param(
            "search_dates",
            {**DATES, "booking_codes": ["Y f bc=X"]},
            "booking code",
            {"trip_type": "ONE_WAY", "count": 0, "dates": []},
            id="search_dates-booking-code",
        ),
        *(
            pytest.param(
                tool,
                {**ROUND_TRIP, argument: value},
                argument,
                FLIGHT_FAILURE,
                id=f"{tool}-{argument}-{label}",
            )
            for tool, argument, label, value in [
                ("search_flights", "outbound_routing", "newline", "UA+\nf bc=Y"),
                ("search_flights", "return_routing", "control", "UA+\x00"),
                ("search_flights", "outbound_routing", "bidi", "UA+\u202e"),
                ("search_flights", "return_routing", "too-long", "UA+ " * 51),
            ]
        ),
        pytest.param(
            "show_flight_details",
            {**ROUND_TRIP, "outbound_routing": "UA+\r\nX"},
            "outbound_routing",
            {"trip_type": "ROUND_TRIP", "rank": 1, "detail": {"slices": []}},
            id="show_flight_details-outbound_routing-newline",
        ),
        pytest.param(
            "search_flights",
            {**ROUND_TRIP, "adults": 1, "seniors": 1, "infants_in_lap": 3},
            "lap infants",
            FLIGHT_FAILURE,
            id="search_flights-lap-infants",
        ),
        pytest.param(
            "search_dates",
            {**DATES, "infants_in_lap": 2},
            "lap infants",
            {"trip_type": "ONE_WAY", "count": 0, "dates": []},
            id="search_dates-lap-infants",
        ),
    ],
)
def test_tool_failures_return_structured_error(
    clients, monkeypatch, tool, arguments, error_part, expected
):
    _airline_search_fails(monkeypatch)

    result = _call(tool, arguments)

    assert result["success"] is False
    assert error_part in result["error"]
    assert {key: result[key] for key in expected} == expected
    # Rejected before any Matrix client exists.
    assert clients == []


def test_registered_tools_resource_and_shared_descriptions_stay_in_sync():
    tools = asyncio.run(server.mcp.list_tools())
    names = [tool.name for tool in tools]

    resource = asyncio.run(
        server.mcp.read_resource("resource://itamx-mcp/configuration")
    )
    text = resource.contents[0].content
    config = json.loads(text)
    assert [tool["name"] for tool in config["tools"]] == names
    assert "http_endpoint" not in config
    assert "/app/" not in text and "127.0.0.1" not in text

    descriptions: dict[str, set[str]] = {}
    for tool in tools:
        assert tool.description and tool.annotations.read_only_hint is True
        assert tool.annotations.open_world_hint is (tool.name in MATRIX_TOOLS)
        for name, schema in tool.parameters["properties"].items():
            assert schema.get("description"), f"{tool.name}.{name} has no description"
            descriptions.setdefault(name, set()).add(schema["description"])
    drifted = {
        name: texts
        for name, texts in descriptions.items()
        if len(texts) > 1 and name not in PER_TOOL_PARAMETERS
    }
    assert drifted == {}
    assert set(MATRIX_TOOLS) < set(names)

    # Bounds the schema enforces before a tool runs.
    schemas = {tool.name: tool.parameters["properties"] for tool in tools}
    rank = schemas["show_flight_details"]["rank"]
    assert rank["maximum"] == schemas["search_flights"]["limit"]["maximum"] == 100
    legs = schemas["search_multi_city"]["legs"]
    assert (legs["minItems"], legs["maxItems"]) == (2, 6)
