"""Matrix search services behind the MCP tools: params models, execute_*(), serializers."""

from __future__ import annotations

import datetime as dt
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Any

from pydantic import BaseModel, Field

from itamx import airlines as airline_db
from itamx.client import DEFAULT_PAGE_SIZE, MatrixClient, PaxCount, Slice
from itamx.models import SearchResponse, Solution
from itamx.request_options import SearchOptions
from itamx.search_builder import (
    build_pax_count,
    build_routing,
    build_trip_slices,
    check_leg_dates,
    raw_routing,
    rbd_command,
)
from itamx.validation import parse_time_ranges, parse_weekdays

ClientFactory = Callable[[], MatrixClient]

VALID_CABINS = {"COACH", "PREMIUM_COACH", "BUSINESS", "FIRST"}
VALID_SORTS = {"default", "price", "duration", "departureTime", "arrivalTime"}
# Orderings Matrix cannot produce; they are applied client-side over a wider page.
CLIENT_SIDE_SORTS = {"departureTime", "arrivalTime"}
# Date search keeps one itinerary per date, so it supports only orderings Matrix
# can apply to that single result.
DATE_SEARCH_SORTS = {"default", "price", "duration"}
# Overall bound for a date sweep; one Matrix search takes 16-40s or more.
DATE_SEARCH_DEADLINE_SECONDS = 60.0
# Measured live: 8 concurrent single-date searches finished 8 dates in 50s wall
# (18-50s each), where 3 workers finished 5 of 6 dates in 60s.
DATE_SEARCH_MAX_WORKERS = 8
# Largest `limit` a search accepts and largest `rank` show_flight_details expands.
MAX_SOLUTION_LIMIT = 100
# Page requested when solutions are re-sorted (time sorts) or filtered
# (max_duration_hours) locally. It is fixed, never derived from `limit` or `rank`, so
# search_flights and show_flight_details sort or filter the same Matrix solutions:
# rank N is the Nth search result whatever limit the search used.
LOCAL_ORDER_PAGE_SIZE = max(DEFAULT_PAGE_SIZE, MAX_SOLUTION_LIMIT)
# Matrix's own leg limit is not documented; 6 bounds the request size.
MAX_MULTI_CITY_LEGS = 6

# Parameter descriptions shared by the MCP tool signatures.
SORT_DESCRIPTION = (
    "price or default: cheapest first (Matrix's own order); duration: shortest first; "
    "departureTime or arrivalTime: earliest first, sorted locally over the "
    f"{LOCAL_ORDER_PAGE_SIZE} cheapest solutions Matrix returns"
)
DATE_SORT_DESCRIPTION = (
    "Which itinerary to keep per date: price or default keeps the cheapest, duration the "
    "shortest. Dates are always returned cheapest first. departureTime and arrivalTime "
    "are not supported here"
)
SALES_CITY_DESCRIPTION = (
    "IATA city code for the point of sale. Matrix defaults the point of sale to the trip "
    "origin, so a foreign origin is priced in that market and currency (e.g. KEF in ISK). "
    "Pass the traveller's home city to get home-market pricing"
)
CURRENCY_DESCRIPTION = (
    "ISO 4217 currency code; overrides the currency Matrix picks from the point of sale"
)
MAX_DURATION_DESCRIPTION = (
    "Drop itineraries whose total flying-plus-connection time across all slices exceeds "
    f"this many hours (local post-filter over the first {LOCAL_ORDER_PAGE_SIZE} "
    "solutions Matrix returns: the cheapest, or the shortest with sort duration)"
)


class PassengerCounts(BaseModel):
    """Passenger mix shared by every search."""

    adults: int = Field(1, ge=1, le=9)
    seniors: int = Field(0, ge=0, le=9)
    youths: int = Field(0, ge=0, le=9)
    children: int = Field(0, ge=0, le=9)
    infants_seat: int = Field(0, ge=0, le=9)
    infants_lap: int = Field(0, ge=0, le=9)

    def pax_count(self) -> PaxCount:
        return build_pax_count(
            adults=self.adults,
            seniors=self.seniors,
            youths=self.youths,
            children=self.children,
            infants_seat=self.infants_seat,
            infants_lap=self.infants_lap,
        )


class FlightSearchParams(PassengerCounts):
    """Parameters for a specific-date Matrix flight search."""

    source: str = Field(description="Source IATA city or airport code")
    destination: str = Field(description="Destination IATA city or airport code")
    depart_date: str = Field(description="Outbound travel date in YYYY-MM-DD format")
    return_date: str | None = Field(None, description="Return date for round trips")
    cabin: str = Field("COACH", description="COACH, PREMIUM_COACH, BUSINESS, or FIRST")
    max_stops: int | None = Field(
        None,
        ge=0,
        description="Matrix max stops relative to route minimum",
    )
    airlines: list[str] | None = Field(None, description="Airline IATA codes or names")
    via: str | None = Field(None, description="Transit airport for both directions")
    outbound_time: str | None = Field(
        None, description="Outbound time window, e.g. '6-12'"
    )
    return_time: str | None = Field(
        None, description="Return time window, e.g. '18-24'"
    )
    outbound_routing: str | None = Field(
        None,
        description="Raw Matrix routing for the outbound slice; replaces airlines/via",
    )
    return_routing: str | None = Field(
        None,
        description="Raw Matrix routing for the return slice; replaces airlines/via",
    )
    booking_codes: list[str] | None = Field(
        None,
        description="Restrict fares to these booking classes (RBDs), one letter each, "
        "e.g. ['Y'] for full-fare economy",
    )
    flex_days: int = Field(0, ge=0, le=7, description="Date flexibility on each side")
    max_duration_hours: int | None = Field(
        None, ge=1, description=MAX_DURATION_DESCRIPTION
    )
    currency: str | None = Field(None, description=CURRENCY_DESCRIPTION)
    sales_city: str | None = Field(None, description=SALES_CITY_DESCRIPTION)
    sort: str = Field("price", description=SORT_DESCRIPTION)
    limit: int = Field(
        10, ge=1, le=MAX_SOLUTION_LIMIT, description="Maximum serialized solutions"
    )


class FlightDetailParams(FlightSearchParams):
    """Parameters for searching and expanding one Matrix solution."""

    rank: int = Field(
        1,
        ge=1,
        le=MAX_SOLUTION_LIMIT,
        description="Rank to expand after applying the requested sort",
    )


class DateSearchParams(PassengerCounts):
    """Parameters for scanning multiple Matrix departure dates."""

    source: str = Field(description="Source IATA city or airport code")
    destination: str = Field(description="Destination IATA city or airport code")
    start_date: str = Field(description="First outbound date in YYYY-MM-DD format")
    end_date: str = Field(description="Last outbound date in YYYY-MM-DD format")
    duration_days: int = Field(
        0,
        ge=0,
        le=60,
        description="Round-trip stay length; 0 means one-way",
    )
    departure_weekdays: list[str] | None = Field(
        None, description="Optional weekday filters"
    )
    cabin: str = Field("COACH", description="COACH, PREMIUM_COACH, BUSINESS, or FIRST")
    max_stops: int | None = Field(None, ge=0)
    airlines: list[str] | None = None
    via: str | None = None
    outbound_time: str | None = None
    return_time: str | None = None
    booking_codes: list[str] | None = None
    currency: str | None = Field(None, description=CURRENCY_DESCRIPTION)
    sales_city: str | None = Field(None, description=SALES_CITY_DESCRIPTION)
    sort: str = Field("price", description=DATE_SORT_DESCRIPTION)
    limit: int = Field(20, ge=1, le=100, description="Maximum date results")


class MultiCityLeg(BaseModel):
    """One leg of a multi-city itinerary."""

    origin: str = Field(
        description="IATA airport or city code(s) departed from, e.g. 'JFK'"
    )
    destination: str = Field(
        description="IATA airport or city code(s) arrived at, e.g. 'LHR'"
    )
    date: str = Field(description="Departure date, YYYY-MM-DD, e.g. '2027-03-14'")


class MultiCitySearchParams(PassengerCounts):
    """Parameters for a multi-city (open-jaw) Matrix search."""

    legs: list[MultiCityLeg] = Field(
        min_length=2, max_length=MAX_MULTI_CITY_LEGS, description="Legs in travel order"
    )
    cabin: str = Field("COACH", description="COACH, PREMIUM_COACH, BUSINESS, or FIRST")
    max_stops: int | None = Field(None, ge=0)
    airlines: list[str] | None = None
    currency: str | None = Field(None, description=CURRENCY_DESCRIPTION)
    sales_city: str | None = Field(None, description=SALES_CITY_DESCRIPTION)
    sort: str = Field("price", description=SORT_DESCRIPTION)
    limit: int = Field(
        10, ge=1, le=MAX_SOLUTION_LIMIT, description="Maximum serialized solutions"
    )


class LookupParams(BaseModel):
    """Parameters for Matrix location autocomplete."""

    query: str = Field(description="Partial city, airport name, or IATA code")
    limit: int = Field(10, ge=1, le=50)


class AirlineLookupParams(BaseModel):
    """Parameters for airline code/name lookup."""

    query: str | None = Field(
        None, description="Carrier name, IATA code, ICAO code, or callsign"
    )
    limit: int = Field(25, ge=1, le=2000)


def validate_cabin(cabin: str) -> str:
    value = cabin.upper()
    if value not in VALID_CABINS:
        raise ValueError(f"cabin must be one of {', '.join(sorted(VALID_CABINS))}")
    return value


def validate_sort(sort: str) -> str:
    if sort not in VALID_SORTS:
        raise ValueError(f"sort must be one of {', '.join(sorted(VALID_SORTS))}")
    return sort


def validate_date_sort(sort: str) -> str:
    if sort not in DATE_SEARCH_SORTS:
        raise ValueError(
            f"search_dates sort must be one of {', '.join(sorted(DATE_SEARCH_SORTS))} "
            f"(got {sort!r}); it keeps one itinerary per date, so time orderings "
            "are not supported"
        )
    return sort


def parse_date(value: str) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"date must be YYYY-MM-DD (got {value!r})")


_PRICE_RE = re.compile(r"^([A-Z]{3})([\d.]+)$")


def price_float(value: str | None) -> float | None:
    """The amount of a Matrix display price such as 'USD309.50', else None."""
    if not value:
        return None
    match = _PRICE_RE.match(value)
    return float(match.group(2)) if match else None


def serialize_solution(solution: Solution) -> dict[str, Any]:
    slices = []
    for slice_ in solution.itinerary.slices:
        slices.append(
            {
                "source": slice_.origin.code,
                "destination": slice_.destination.code,
                "departure": slice_.departure,
                "arrival": slice_.arrival,
                "flights": slice_.flights,
                "cabins": slice_.cabins,
                "duration_minutes": slice_.duration,
                "stops": max(0, len(slice_.flights) - 1),
            }
        )

    return {
        "id": solution.id,
        "price": solution.displayTotal,
        "price_value": price_float(solution.displayTotal),
        "carriers": [carrier.code for carrier in solution.itinerary.carriers],
        "duration_minutes": sum(
            slice_.duration for slice_ in solution.itinerary.slices
        ),
        "slices": slices,
    }


def _solution_sort_key(solution: Solution, sort: str) -> tuple[bool, float | str]:
    if sort == "default":
        return (False, "")
    if sort == "duration":
        return (False, sum(slice_.duration for slice_ in solution.itinerary.slices))
    if sort == "departureTime":
        departure = (
            solution.itinerary.slices[0].departure if solution.itinerary.slices else ""
        )
        return (not bool(departure), departure)
    if sort == "arrivalTime":
        arrival = (
            solution.itinerary.slices[-1].arrival if solution.itinerary.slices else ""
        )
        return (not bool(arrival), arrival)
    price = price_float(solution.displayTotal)
    return (price is None, price if price is not None else float("inf"))


def sorted_solutions(
    raw: dict[str, Any],
    *,
    sort: str = "price",
) -> tuple[SearchResponse, list[Solution]]:
    parsed = SearchResponse.model_validate(raw)
    sort = validate_sort(sort)
    if sort == "default":
        return parsed, list(parsed.solutionList.solutions)

    solutions = sorted(
        parsed.solutionList.solutions,
        key=lambda solution: _solution_sort_key(solution, sort),
    )
    return parsed, solutions


def filter_by_max_duration(
    solutions: list[Solution], max_duration_hours: int | None
) -> list[Solution]:
    """Keep solutions whose summed slice duration is at most `max_duration_hours`."""
    if max_duration_hours is None:
        return solutions
    max_minutes = max_duration_hours * 60
    return [
        solution
        for solution in solutions
        if sum(slice_.duration for slice_ in solution.itinerary.slices) <= max_minutes
    ]


def _page_size(requested: int, sort: str, *, post_filtered: bool = False) -> int:
    """Matrix page size for `requested` solutions (a search limit or a detail rank).

    Matrix pages in its own order (cheapest first, or shortest for duration), so
    the first `requested` solutions of any page are the same. A local time sort or
    post-filter needs more than `requested` solutions to choose from, and must see
    the same solutions for every `requested`: it gets the fixed
    LOCAL_ORDER_PAGE_SIZE.
    """
    if sort in CLIENT_SIDE_SORTS or post_filtered:
        return LOCAL_ORDER_PAGE_SIZE
    return requested


def _search_with_client(
    client: MatrixClient,
    slices: list[Slice],
    pax: PaxCount,
    options: SearchOptions,
) -> dict[str, Any]:
    return client.search(slices=slices, pax=pax, **options.search_kwargs())


def _flight_request_parts(
    params: FlightSearchParams,
    *,
    requested: int,
) -> tuple[list[Slice], PaxCount, SearchOptions]:
    parse_date(params.depart_date)
    if params.return_date:
        parse_date(params.return_date)
    cabin = validate_cabin(params.cabin)
    sort = validate_sort(params.sort)
    routing = build_routing(params.airlines, params.via)
    command = rbd_command(params.booking_codes)
    slices = build_trip_slices(
        origin=params.source.upper(),
        destination=params.destination.upper(),
        depart=params.depart_date,
        ret=params.return_date,
        flex=params.flex_days,
        # Raw routing replaces the airlines/via routing for its slice; blank raw
        # routing is none.
        outbound_routing=raw_routing(params.outbound_routing, "outbound_routing")
        or routing,
        return_routing=raw_routing(params.return_routing, "return_routing") or routing,
        outbound_command=command,
        return_command=command,
        outbound_time_ranges=parse_time_ranges(params.outbound_time),
        return_time_ranges=parse_time_ranges(params.return_time),
    )
    pax = params.pax_count()
    options = SearchOptions(
        cabin=cabin,
        max_stops=params.max_stops,
        page_size=_page_size(
            requested,
            sort,
            post_filtered=params.max_duration_hours is not None,
        ),
        sorts=sort,
        currency=params.currency,
        sales_city=params.sales_city,
    )
    return slices, pax, options


def execute_flight_search(
    params: FlightSearchParams,
    *,
    client_factory: ClientFactory = MatrixClient,
) -> dict[str, Any]:
    try:
        slices, pax, options = _flight_request_parts(params, requested=params.limit)
        with client_factory() as client:
            raw = _search_with_client(client, slices, pax, options)

        parsed, solutions = sorted_solutions(raw, sort=params.sort)
        solutions = filter_by_max_duration(solutions, params.max_duration_hours)
        serialized = [
            serialize_solution(solution) for solution in solutions[: params.limit]
        ]
        return {
            "success": True,
            "trip_type": "ROUND_TRIP" if params.return_date else "ONE_WAY",
            "count": len(serialized),
            "total_count": parsed.solutionCount or len(solutions),
            "solutions": serialized,
        }
    except Exception as exc:
        return {
            "success": False,
            "error": str(exc),
            "trip_type": "ROUND_TRIP" if params.return_date else "ONE_WAY",
            "count": 0,
            "solutions": [],
        }


def _aircraft_for_segment(segment: dict[str, Any]) -> str | None:
    for leg in segment.get("legs", []):
        aircraft = leg.get("aircraft", {})
        short_name: str | None = aircraft.get("shortName")
        if short_name:
            return short_name
    return None


def serialize_booking_detail(
    booking: dict[str, Any] | None,
    *,
    fallback_solution: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    booking_slices = (booking or {}).get("itinerary", {}).get("slices", [])
    fallback_slices = (fallback_solution or {}).get("itinerary", {}).get("slices", [])
    source_slices = booking_slices or fallback_slices

    out = []
    for index, slice_ in enumerate(source_slices):
        segments = []
        for segment in slice_.get("segments", []):
            booking_infos = segment.get("bookingInfos", [])
            segments.append(
                {
                    "carrier": segment.get("carrier", {}).get("code"),
                    "flight": segment.get("flight", {}).get("number"),
                    "source": segment.get("origin", {}).get("code"),
                    "destination": segment.get("destination", {}).get("code"),
                    "departure": segment.get("departure"),
                    "arrival": segment.get("arrival"),
                    "duration_minutes": segment.get("duration"),
                    "booking_codes": [
                        info.get("bookingCode")
                        for info in booking_infos
                        if info.get("bookingCode")
                    ],
                    "cabins": sorted(
                        {
                            info.get("cabin")
                            for info in booking_infos
                            if info.get("cabin")
                        }
                    ),
                    "aircraft": _aircraft_for_segment(segment),
                }
            )

        duration = slice_.get("duration")
        if not duration:
            duration = sum(
                segment.get("duration", 0) for segment in slice_.get("segments", [])
            )
            if not duration and index < len(fallback_slices):
                duration = fallback_slices[index].get("duration")

        out.append(
            {
                "source": slice_.get("origin", {}).get("code"),
                "destination": slice_.get("destination", {}).get("code"),
                "departure": slice_.get("departure"),
                "arrival": slice_.get("arrival"),
                "duration_minutes": duration,
                "stop_count": slice_.get("stopCount"),
                "segments": segments,
            }
        )
    return out


def execute_flight_detail(
    params: FlightDetailParams,
    *,
    client_factory: ClientFactory = MatrixClient,
) -> dict[str, Any]:
    try:
        slices, pax, options = _flight_request_parts(params, requested=params.rank)
        with client_factory() as client:
            raw = _search_with_client(client, slices, pax, options)
            _, solutions = sorted_solutions(raw, sort=params.sort)
            solutions = filter_by_max_duration(solutions, params.max_duration_hours)
            if not solutions:
                raise ValueError("No solutions returned")
            if params.rank > len(solutions):
                raise ValueError(f"Only {len(solutions)} solutions available")
            target = solutions[params.rank - 1]
            detail = client.detail(
                raw,
                target.id,
                slices,
                pax=pax,
                **options.detail_kwargs(),
            )

        target_raw = target.model_dump(mode="json", by_alias=True)
        booking = detail.get("bookingDetails", {})
        return {
            "success": True,
            "trip_type": "ROUND_TRIP" if params.return_date else "ONE_WAY",
            "rank": params.rank,
            "solution": serialize_solution(target),
            "detail": {
                "slices": serialize_booking_detail(
                    booking, fallback_solution=target_raw
                ),
                "raw_available": bool(booking),
            },
        }
    except Exception as exc:
        return {
            "success": False,
            "error": str(exc),
            "trip_type": "ROUND_TRIP" if params.return_date else "ONE_WAY",
            "rank": params.rank,
            "detail": {"slices": []},
        }


# Returned by a worker that started after the deadline and made no request.
_DEADLINE_SKIPPED = object()


def _best_for_date(
    client_factory: ClientFactory,
    params: DateSearchParams,
    depart: dt.date,
    routing: str | None,
    command: str | None,
    outbound_time_ranges: list[tuple[str, str]],
    return_time_ranges: list[tuple[str, str]],
    pax: PaxCount,
    options: SearchOptions,
    deadline: float,
) -> dict[str, Any] | object | None:
    """Search one departure date on its own client.

    Returns None when Matrix has no fare, and `_DEADLINE_SKIPPED` when the
    deadline passed before the request could start.
    """
    if time.monotonic() >= deadline:
        return _DEADLINE_SKIPPED
    return_date = (
        depart + dt.timedelta(days=params.duration_days)
        if params.duration_days
        else None
    )
    slices = build_trip_slices(
        origin=params.source.upper(),
        destination=params.destination.upper(),
        depart=depart.isoformat(),
        ret=return_date.isoformat() if return_date else None,
        outbound_routing=routing,
        return_routing=routing,
        outbound_command=command,
        return_command=command,
        outbound_time_ranges=outbound_time_ranges,
        return_time_ranges=return_time_ranges,
    )
    # Each worker owns its client, so a straggler that outlives the sweep never
    # touches a client someone else has closed.
    with client_factory() as client:
        raw = _search_with_client(client, slices, pax, options)
    _, solutions = sorted_solutions(raw, sort=params.sort)
    if not solutions:
        return None
    best = serialize_solution(solutions[0])
    return {
        "depart_date": depart.isoformat(),
        "return_date": return_date.isoformat() if return_date else None,
        "price": best["price"],
        "price_value": best["price_value"],
        "solution": best,
    }


def execute_date_search(
    params: DateSearchParams,
    *,
    client_factory: ClientFactory = MatrixClient,
    deadline_seconds: float = DATE_SEARCH_DEADLINE_SECONDS,
) -> dict[str, Any]:
    """Sweep departure dates concurrently and return the cheapest dates first.

    The sweep returns once every date has finished or `deadline_seconds` has
    passed, whichever is first. Dates still in flight at the deadline are listed
    in `pending_dates` (with `complete: false`) so the caller can re-query them;
    their worker threads finish on their own within the client's per-request
    timeout, and queued dates that never started are cancelled.
    """
    trip_type = "ROUND_TRIP" if params.duration_days else "ONE_WAY"
    try:
        start = parse_date(params.start_date)
        end = parse_date(params.end_date)
        if end < start:
            raise ValueError("end_date must be on or after start_date")
        cabin = validate_cabin(params.cabin)
        sort = validate_date_sort(params.sort)
        weekdays = None
        if params.departure_weekdays:
            weekdays = parse_weekdays(",".join(params.departure_weekdays))

        dates = []
        current = start
        while current <= end:
            if weekdays is None or current.weekday() in weekdays:
                dates.append(current)
            current += dt.timedelta(days=1)
        if not dates:
            raise ValueError(
                "No candidate dates match the requested range and weekdays"
            )

        routing = build_routing(params.airlines, params.via)
        # Validate once, before any worker or client exists.
        command = rbd_command(params.booking_codes)
        outbound_time_ranges = parse_time_ranges(params.outbound_time)
        return_time_ranges = parse_time_ranges(params.return_time)
        pax = params.pax_count()
        options = SearchOptions(
            cabin=cabin,
            max_stops=params.max_stops,
            page_size=1,
            sorts=sort,
            currency=params.currency,
            sales_city=params.sales_city,
        )

        deadline = time.monotonic() + deadline_seconds
        executor = ThreadPoolExecutor(
            max_workers=min(DATE_SEARCH_MAX_WORKERS, len(dates)),
            thread_name_prefix="itamx-dates",
        )
        try:
            futures = {
                executor.submit(
                    _best_for_date,
                    client_factory,
                    params,
                    depart,
                    routing,
                    command,
                    outbound_time_ranges,
                    return_time_ranges,
                    pax,
                    options,
                    deadline,
                ): depart
                for depart in dates
            }
            done, not_done = wait(
                futures, timeout=max(0.0, deadline - time.monotonic())
            )
        finally:
            # Never block on stragglers: cancel queued dates and return now.
            executor.shutdown(wait=False, cancel_futures=True)

        results: list[dict[str, Any]] = []
        failed: list[dict[str, str]] = []
        # Dates still running at the deadline, plus dates whose worker started
        # too late and skipped the request, are pending, not "no fare".
        pending = [futures[future] for future in not_done]
        for future in done:
            depart = futures[future]
            try:
                entry = future.result()
            except Exception as exc:
                failed.append({"date": depart.isoformat(), "error": str(exc)})
                continue
            if entry is _DEADLINE_SKIPPED:
                pending.append(depart)
            elif isinstance(entry, dict):
                results.append(entry)
        failed.sort(key=lambda item: item["date"])
        pending_dates = sorted(depart.isoformat() for depart in pending)

        if len(failed) == len(dates):
            return {
                "success": False,
                "error": f"All {len(dates)} dates failed; first error: {failed[0]['error']}",
                "trip_type": trip_type,
                "count": 0,
                "dates": [],
                "failed_dates": failed,
            }

        results.sort(
            key=lambda item: (
                item["price_value"] is None,
                (
                    item["price_value"]
                    if item["price_value"] is not None
                    else float("inf")
                ),
                item["depart_date"],
            )
        )
        results = results[: params.limit]
        return {
            "success": True,
            "trip_type": trip_type,
            "date_range": f"{params.start_date} to {params.end_date}",
            "complete": not pending_dates,
            "count": len(results),
            "dates": results,
            "pending_dates": pending_dates,
            "failed_dates": failed,
        }
    except Exception as exc:
        return {
            "success": False,
            "error": str(exc),
            "trip_type": trip_type,
            "count": 0,
            "dates": [],
        }


def execute_multi_city_search(
    params: MultiCitySearchParams,
    *,
    client_factory: ClientFactory = MatrixClient,
) -> dict[str, Any]:
    """Search a multi-city itinerary; same result shape as `execute_flight_search`."""
    try:
        cabin = validate_cabin(params.cabin)
        sort = validate_sort(params.sort)
        routing = build_routing(params.airlines, None)
        dates = check_leg_dates([leg.date for leg in params.legs])
        slices = [
            Slice(
                origin=leg.origin.strip().upper(),
                destination=leg.destination.strip().upper(),
                date=date,
                route_language=routing,
            )
            for leg, date in zip(params.legs, dates, strict=True)
        ]
        pax = params.pax_count()
        options = SearchOptions(
            cabin=cabin,
            max_stops=params.max_stops,
            page_size=_page_size(params.limit, sort),
            sorts=sort,
            currency=params.currency,
            sales_city=params.sales_city,
        )
        with client_factory() as client:
            raw = _search_with_client(client, slices, pax, options)

        parsed, solutions = sorted_solutions(raw, sort=sort)
        serialized = [
            serialize_solution(solution) for solution in solutions[: params.limit]
        ]
        return {
            "success": True,
            "trip_type": "MULTI_CITY",
            "count": len(serialized),
            "total_count": parsed.solutionCount or len(solutions),
            "solutions": serialized,
        }
    except Exception as exc:
        return {
            "success": False,
            "error": str(exc),
            "trip_type": "MULTI_CITY",
            "count": 0,
            "solutions": [],
        }


def execute_location_lookup(
    params: LookupParams,
    *,
    client_factory: ClientFactory = MatrixClient,
) -> dict[str, Any]:
    try:
        with client_factory() as client:
            locations = client.lookup_locations(params.query, page_size=params.limit)
        return {"success": True, "count": len(locations), "locations": locations}
    except Exception as exc:
        return {"success": False, "error": str(exc), "count": 0, "locations": []}


def execute_airline_lookup(params: AirlineLookupParams) -> dict[str, Any]:
    try:
        if not params.query:
            airlines = list(airline_db.all_airlines().values())[: params.limit]
        else:
            airlines = airline_db.search(params.query, limit=params.limit)
        return {"success": True, "count": len(airlines), "airlines": airlines}
    except Exception as exc:
        return {"success": False, "error": str(exc), "count": 0, "airlines": []}
