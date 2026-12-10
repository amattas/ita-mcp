#!/usr/bin/env python3
"""ITA Matrix MCP server: the FastMCP instance, its tools, resource and prompts.

Run over stdio with ``python -m src.server``; ``python -m src.server_remote`` serves
the same instance over streamable HTTP with path-secret authentication.

Every parameter shared between tools is defined once below as an ``Annotated`` alias,
so its type, bounds and description cannot drift between tools.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal, get_args

from fastmcp import FastMCP
from pydantic import BeforeValidator, Field

from ._version import __version__
from .services.flights import (
    CURRENCY_DESCRIPTION,
    DATE_SORT_DESCRIPTION,
    LOCAL_ORDER_PAGE_SIZE,
    MAX_DURATION_DESCRIPTION,
    MAX_MULTI_CITY_LEGS,
    MAX_SOLUTION_LIMIT,
    SALES_CITY_DESCRIPTION,
    SORT_DESCRIPTION,
    AirlineLookupParams,
    DateSearchParams,
    FlightDetailParams,
    FlightSearchParams,
    LookupParams,
    MultiCityLeg,
    MultiCitySearchParams,
    execute_airline_lookup,
    execute_date_search,
    execute_flight_detail,
    execute_flight_search,
    execute_location_lookup,
    execute_multi_city_search,
)
from .services.search_builder import MAX_ROUTING_LENGTH

INSTRUCTIONS = f"""\
ITA Matrix airfare search. Read-only. Each Matrix query takes roughly 15-60 s.

Which tool
- Resolve names to codes first: search_locations (cities/airports), search_airlines \
(carriers). The search tools take IATA codes.
- Fixed dates: search_flights (one-way, or round trip with return_date). Several legs or \
open-jaw: search_multi_city.
- "Which date is cheapest?": search_dates over the range (duration_days > 0 for round \
trips), then search_flights on the chosen date for the full set of options.
- Fare classes, segments and aircraft for one result: show_flight_details with rank = its \
1-based position in search_flights' solutions and the SAME arguments (filters, sort, \
flex_days, max_duration_hours); limit does not matter. Different arguments rank a \
different list. It re-runs the live search, so if Matrix's results changed in between, \
the rank can land on another itinerary: check that the returned solution matches.

Point of sale and currency
- Matrix prices from the origin's market unless sales_city is set (a KEF origin is priced \
in ISK). Pass the traveller's home city as sales_city for home-market fares; currency only \
changes the currency fares are shown in.

Results
- price is a display string such as 'USD309.50'; price_value is the number. Durations are \
minutes; departure/arrival are local timestamps. Solutions come back in the requested sort \
order. total_count is Matrix's count before limit and local filters. Time sorts and \
max_duration_hours work over the first {LOCAL_ORDER_PAGE_SIZE} solutions Matrix returns \
(cheapest, or shortest for sort duration), so they can return fewer than limit even when \
Matrix has more matches.

Errors
- Tools report failure as success: false with an error message instead of raising: fix the \
argument it names, or narrow the query, and retry. Arguments outside the published schema \
are rejected before the tool runs.
- success: true with zero solutions means nothing matched: relax max_stops, airlines, \
booking_codes, time windows or max_duration_hours.
- search_dates stops after about 60 s: complete: false means pending_dates were not searched \
in time; re-query them (a shorter range). failed_dates lists dates whose search errored.
"""

mcp = FastMCP("ITA Matrix MCP Server", instructions=INSTRUCTIONS, version=__version__)

MATRIX_TOOL = {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": True}
LOCAL_TOOL = {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False}


def _upper(value: Any) -> Any:
    return value.upper() if isinstance(value, str) else value


# --- Shared parameter definitions -------------------------------------------------------

Source = Annotated[
    str,
    Field(
        description="Origin IATA airport or city code; comma-separate several, "
        "e.g. 'JFK', 'NYC' or 'JFK,EWR'"
    ),
]
Destination = Annotated[
    str,
    Field(
        description="Destination IATA airport or city code; comma-separate several, "
        "e.g. 'LHR', 'LON' or 'LHR,LGW'"
    ),
]
DepartDate = Annotated[
    str, Field(description="Outbound date, YYYY-MM-DD, e.g. '2027-03-14'")
]
ReturnDate = Annotated[
    str | None,
    Field(description="Return date, YYYY-MM-DD, e.g. '2027-03-21'; omit for one-way"),
]
CabinName = Literal["COACH", "PREMIUM_COACH", "BUSINESS", "FIRST"]
SortName = Literal["price", "default", "duration", "departureTime", "arrivalTime"]
DateSortName = Literal["price", "default", "duration"]

Cabin = Annotated[
    CabinName,
    BeforeValidator(_upper),
    Field(
        description="Cabin to price: COACH (economy), PREMIUM_COACH, BUSINESS or FIRST; "
        "case-insensitive, e.g. 'BUSINESS'"
    ),
]
MaxStops = Annotated[
    int | None,
    Field(
        ge=0,
        description="Extra stops allowed beyond the fewest the route needs: 0 keeps only "
        "minimum-stop itineraries (nonstop where one exists), e.g. 1. Omit for no limit",
    ),
]
Airlines = Annotated[
    list[str] | None,
    Field(
        description="Carriers every flight must be on: IATA codes or names, "
        "e.g. ['UA'] or ['Lufthansa', 'LX']. Names are resolved with the bundled "
        "airline table; use search_airlines to check"
    ),
]
Via = Annotated[
    str | None,
    Field(description="Connection airport required in both directions, e.g. 'ORD'"),
]
ROUTING_CONSTRAINTS = (
    f"Printable ASCII, at most {MAX_ROUTING_LENGTH} characters, no line breaks; "
    "blank means no raw routing (airlines and via apply)"
)
OutboundRouting = Annotated[
    str | None,
    Field(
        description="Raw Matrix routing language for the outbound slice, e.g. 'UA+' "
        "(UA flights only) or 'UA+ ORD UA+' (UA via ORD). Replaces the routing built from "
        "airlines and via for this slice; max_stops and booking_codes still apply. "
        f"{ROUTING_CONSTRAINTS}"
    ),
]
ReturnRouting = Annotated[
    str | None,
    Field(
        description="Raw Matrix routing language for the return slice, e.g. 'UA+ ORD UA+'. "
        "Replaces the routing built from airlines and via for this slice; max_stops and "
        f"booking_codes still apply. {ROUTING_CONSTRAINTS}"
    ),
]
OutboundTime = Annotated[
    str | None,
    Field(
        description="Outbound departure window(s), local hours HH-HH or HH:MM-HH:MM, "
        "comma-separated, e.g. '6-12' or '0-6,18-23'"
    ),
]
ReturnTime = Annotated[
    str | None,
    Field(
        description="Return departure window(s), local hours HH-HH or HH:MM-HH:MM, "
        "comma-separated, e.g. '18-24'"
    ),
]
BookingCodes = Annotated[
    list[str] | None,
    Field(
        description="Booking classes (RBDs) fares must book into, applied to every "
        "slice; each one letter A-Z (case-insensitive), e.g. ['Y'] for full-fare "
        "(typically refundable) economy or ['Y', 'B', 'M']"
    ),
]
FlexDays = Annotated[
    int,
    Field(
        ge=0,
        le=7,
        description="Also search this many days before and after each date (0-7), e.g. 2",
    ),
]
MaxDurationHours = Annotated[
    int | None, Field(ge=1, description=f"{MAX_DURATION_DESCRIPTION}, e.g. 14")
]
Currency = Annotated[
    str | None, Field(description=f"{CURRENCY_DESCRIPTION}, e.g. 'USD'")
]
SalesCity = Annotated[
    str | None, Field(description=f"{SALES_CITY_DESCRIPTION}, e.g. 'NYC'")
]
Sort = Annotated[SortName, Field(description=SORT_DESCRIPTION)]
DateSort = Annotated[DateSortName, Field(description=DATE_SORT_DESCRIPTION)]
Adults = Annotated[
    int, Field(ge=1, le=9, description="Adult passengers aged 18-64 (1-9), e.g. 2")
]
Seniors = Annotated[
    int, Field(ge=0, le=9, description="Senior passengers aged 65+ (0-9), e.g. 1")
]
Youths = Annotated[
    int, Field(ge=0, le=9, description="Youth passengers aged 12-17 (0-9), e.g. 1")
]
Children = Annotated[
    int, Field(ge=0, le=9, description="Child passengers aged 2-11 (0-9), e.g. 1")
]
InfantsInSeat = Annotated[
    int,
    Field(ge=0, le=9, description="Infants under 2 with their own seat (0-9), e.g. 1"),
]
InfantsInLap = Annotated[
    int,
    Field(
        ge=0,
        le=9,
        description="Infants under 2 on an adult's or senior's lap (0-9), at most "
        "adults + seniors (one lap infant each), e.g. 1",
    ),
]
SolutionLimit = Annotated[
    int,
    Field(
        ge=1,
        le=MAX_SOLUTION_LIMIT,
        description=f"Maximum solutions to return (1-{MAX_SOLUTION_LIMIT}), e.g. 10",
    ),
]
Weekday = Annotated[
    Literal["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"], BeforeValidator(_upper)
]


# --- Tools --------------------------------------------------------------------------------


@mcp.tool(annotations={"title": "Search Flights", **MATRIX_TOOL})
def search_flights(
    source: Source,
    destination: Destination,
    depart_date: DepartDate,
    return_date: ReturnDate = None,
    cabin: Cabin = "COACH",
    max_stops: MaxStops = None,
    airlines: Airlines = None,
    via: Via = None,
    outbound_routing: OutboundRouting = None,
    return_routing: ReturnRouting = None,
    outbound_time: OutboundTime = None,
    return_time: ReturnTime = None,
    booking_codes: BookingCodes = None,
    flex_days: FlexDays = 0,
    max_duration_hours: MaxDurationHours = None,
    adults: Adults = 1,
    seniors: Seniors = 0,
    youths: Youths = 0,
    children: Children = 0,
    infants_in_seat: InfantsInSeat = 0,
    infants_in_lap: InfantsInLap = 0,
    currency: Currency = None,
    sales_city: SalesCity = None,
    sort: Sort = "price",
    limit: SolutionLimit = 10,
) -> dict[str, Any]:
    """Price one-way or round-trip itineraries on fixed dates.

    Use for concrete dates; use search_dates to find the cheapest date first.
    Returns trip_type, count, total_count and solutions[] (id, price, price_value,
    carriers, duration_minutes, slices[] with departure, arrival, flights, cabins, stops),
    at most `limit`, in `sort` order. Expand one with show_flight_details using the same
    arguments. On failure: success false and error.
    """
    return execute_flight_search(
        FlightSearchParams(
            source=source,
            destination=destination,
            depart_date=depart_date,
            return_date=return_date,
            cabin=cabin,
            max_stops=max_stops,
            airlines=airlines,
            via=via,
            outbound_routing=outbound_routing,
            return_routing=return_routing,
            outbound_time=outbound_time,
            return_time=return_time,
            booking_codes=booking_codes,
            flex_days=flex_days,
            max_duration_hours=max_duration_hours,
            adults=adults,
            seniors=seniors,
            youths=youths,
            children=children,
            infants_seat=infants_in_seat,
            infants_lap=infants_in_lap,
            currency=currency,
            sales_city=sales_city,
            sort=sort,
            limit=limit,
        )
    )


@mcp.tool(annotations={"title": "Show Flight Details", **MATRIX_TOOL})
def show_flight_details(
    source: Source,
    destination: Destination,
    depart_date: DepartDate,
    return_date: ReturnDate = None,
    rank: Annotated[
        int,
        Field(
            ge=1,
            le=MAX_SOLUTION_LIMIT,
            description="1-based position of the solution in the search_flights result "
            "made with the same arguments (any limit), e.g. 1 for the first",
        ),
    ] = 1,
    cabin: Cabin = "COACH",
    max_stops: MaxStops = None,
    airlines: Airlines = None,
    via: Via = None,
    outbound_routing: OutboundRouting = None,
    return_routing: ReturnRouting = None,
    outbound_time: OutboundTime = None,
    return_time: ReturnTime = None,
    booking_codes: BookingCodes = None,
    flex_days: FlexDays = 0,
    max_duration_hours: MaxDurationHours = None,
    adults: Adults = 1,
    seniors: Seniors = 0,
    youths: Youths = 0,
    children: Children = 0,
    infants_in_seat: InfantsInSeat = 0,
    infants_in_lap: InfantsInLap = 0,
    currency: Currency = None,
    sales_city: SalesCity = None,
    sort: Sort = "price",
) -> dict[str, Any]:
    """Expand one search_flights result into segments, booking classes and aircraft.

    Re-runs the search, so pass exactly the arguments of the search_flights call whose
    result you are expanding (its limit is not needed), plus its 1-based rank. Rank N
    is the Nth solution of that search for any limit, provided Matrix returns the same
    results again; compare the returned solution with the one you picked. Returns
    solution (as in search_flights) and detail.slices[].segments[] (carrier, flight,
    source, destination, departure, arrival, duration_minutes, booking_codes, cabins,
    aircraft). On failure (e.g. rank beyond the results): success false and error.
    """
    return execute_flight_detail(
        FlightDetailParams(
            source=source,
            destination=destination,
            depart_date=depart_date,
            return_date=return_date,
            rank=rank,
            cabin=cabin,
            max_stops=max_stops,
            airlines=airlines,
            via=via,
            outbound_routing=outbound_routing,
            return_routing=return_routing,
            outbound_time=outbound_time,
            return_time=return_time,
            booking_codes=booking_codes,
            flex_days=flex_days,
            max_duration_hours=max_duration_hours,
            adults=adults,
            seniors=seniors,
            youths=youths,
            children=children,
            infants_seat=infants_in_seat,
            infants_lap=infants_in_lap,
            currency=currency,
            sales_city=sales_city,
            sort=sort,
        )
    )


@mcp.tool(annotations={"title": "Search Dates", **MATRIX_TOOL})
def search_dates(
    source: Source,
    destination: Destination,
    start_date: Annotated[
        str,
        Field(description="First outbound date to try, YYYY-MM-DD, e.g. '2027-03-01'"),
    ],
    end_date: Annotated[
        str,
        Field(
            description="Last outbound date to try (inclusive), YYYY-MM-DD, "
            "e.g. '2027-03-31'"
        ),
    ],
    duration_days: Annotated[
        int,
        Field(
            ge=0,
            le=60,
            description="Stay length in days; each date's return is depart + this. "
            "0 means one-way, e.g. 7",
        ),
    ] = 0,
    departure_weekdays: Annotated[
        list[Weekday] | None,
        Field(
            description="Only try outbound dates on these weekdays, e.g. ['FRI', 'SAT']"
        ),
    ] = None,
    cabin: Cabin = "COACH",
    max_stops: MaxStops = None,
    airlines: Airlines = None,
    via: Via = None,
    outbound_time: OutboundTime = None,
    return_time: ReturnTime = None,
    booking_codes: BookingCodes = None,
    adults: Adults = 1,
    seniors: Seniors = 0,
    youths: Youths = 0,
    children: Children = 0,
    infants_in_seat: InfantsInSeat = 0,
    infants_in_lap: InfantsInLap = 0,
    currency: Currency = None,
    sales_city: SalesCity = None,
    sort: DateSort = "price",
    limit: Annotated[
        int, Field(ge=1, le=100, description="Maximum dates to return (1-100), e.g. 20")
    ] = 20,
) -> dict[str, Any]:
    """Find the cheapest departure dates in a range: one Matrix search per date.

    Use for flexible-date questions, then call search_flights on the chosen date.
    Returns dates[] cheapest first (depart_date, return_date, price, price_value, and
    the kept solution), at most `limit`. Dates are searched concurrently under a ~60 s
    deadline: if complete is false, re-query pending_dates (use a shorter range);
    failed_dates lists dates whose search errored. On failure: success false and error.
    """
    return execute_date_search(
        DateSearchParams(
            source=source,
            destination=destination,
            start_date=start_date,
            end_date=end_date,
            duration_days=duration_days,
            departure_weekdays=departure_weekdays,
            cabin=cabin,
            max_stops=max_stops,
            airlines=airlines,
            via=via,
            outbound_time=outbound_time,
            return_time=return_time,
            booking_codes=booking_codes,
            adults=adults,
            seniors=seniors,
            youths=youths,
            children=children,
            infants_seat=infants_in_seat,
            infants_lap=infants_in_lap,
            currency=currency,
            sales_city=sales_city,
            sort=sort,
            limit=limit,
        )
    )


@mcp.tool(annotations={"title": "Search Multi-City", **MATRIX_TOOL})
def search_multi_city(
    legs: Annotated[
        list[MultiCityLeg],
        Field(
            min_length=2,
            max_length=MAX_MULTI_CITY_LEGS,
            description=f"2 to {MAX_MULTI_CITY_LEGS} legs in travel order (each date on "
            "or after the previous leg's), each {origin, destination, date}, e.g. "
            "[{'origin': 'JFK', 'destination': 'LHR', 'date': '2027-03-14'}, "
            "{'origin': 'CDG', 'destination': 'JFK', 'date': '2027-03-21'}]. Matrix's own "
            f"leg limit is not documented; {MAX_MULTI_CITY_LEGS} is enforced here",
        ),
    ],
    cabin: Cabin = "COACH",
    max_stops: MaxStops = None,
    airlines: Airlines = None,
    adults: Adults = 1,
    seniors: Seniors = 0,
    youths: Youths = 0,
    children: Children = 0,
    infants_in_seat: InfantsInSeat = 0,
    infants_in_lap: InfantsInLap = 0,
    currency: Currency = None,
    sales_city: SalesCity = None,
    sort: Sort = "price",
    limit: SolutionLimit = 10,
) -> dict[str, Any]:
    """Price a multi-city or open-jaw itinerary of two or more legs as one ticket.

    Same result shape as search_flights (trip_type MULTI_CITY, one slice per leg).
    For a simple round trip use search_flights. On failure: success false and error.
    """
    return execute_multi_city_search(
        MultiCitySearchParams(
            legs=legs,
            cabin=cabin,
            max_stops=max_stops,
            airlines=airlines,
            adults=adults,
            seniors=seniors,
            youths=youths,
            children=children,
            infants_seat=infants_in_seat,
            infants_lap=infants_in_lap,
            currency=currency,
            sales_city=sales_city,
            sort=sort,
            limit=limit,
        )
    )


@mcp.tool(annotations={"title": "Search Locations", **MATRIX_TOOL})
def search_locations(
    query: Annotated[
        str,
        Field(
            description="Partial city or airport name, or an IATA code, e.g. 'reykja'"
        ),
    ],
    limit: Annotated[
        int, Field(ge=1, le=50, description="Maximum locations (1-50), e.g. 10")
    ] = 10,
) -> dict[str, Any]:
    """Look up IATA city and airport codes by name (Matrix autocomplete).

    Use before searching when the user gives a place name. Returns locations[] as Matrix
    reports them (code, names, type). On failure: success false and error.
    """
    return execute_location_lookup(LookupParams(query=query, limit=limit))


@mcp.tool(annotations={"title": "Search Airlines", **LOCAL_TOOL})
def search_airlines(
    query: Annotated[
        str | None,
        Field(
            description="Carrier name, IATA or ICAO code, callsign or country, "
            "e.g. 'lufthansa' or 'LH'; omit to list carriers"
        ),
    ] = None,
    limit: Annotated[
        int, Field(ge=1, le=2000, description="Maximum airlines (1-2000), e.g. 25")
    ] = 25,
) -> dict[str, Any]:
    """Resolve airline names to IATA codes from the bundled airline table (no network).

    Returns airlines[] (iata, icao, name, callsign, country). On failure: success false
    and error.
    """
    return execute_airline_lookup(AirlineLookupParams(query=query, limit=limit))


# --- Resources and prompts -----------------------------------------------------------------


@mcp.resource(
    "resource://itamx-mcp/configuration",
    name="itamx MCP Configuration",
    description="Registered itamx MCP tools and input conventions.",
    mime_type="application/json",
)
async def configuration_resource() -> str:
    """Expose the registered tools and input conventions."""
    tools = await mcp.list_tools()
    return json.dumps(
        {
            "server": mcp.name,
            "version": __version__,
            "tools": [
                {
                    "name": tool.name,
                    "title": tool.annotations.title if tool.annotations else None,
                    "summary": (tool.description or "").strip().splitlines()[0],
                }
                for tool in tools
            ],
            "date_format": "YYYY-MM-DD",
            "code_inputs": "IATA city or airport codes; search tools accept "
            "comma-separated codes. Resolve names with search_locations / search_airlines.",
            "cabins": list(get_args(CabinName)),
            "sorts": list(get_args(SortName)),
            "date_sorts": list(get_args(DateSortName)),
        },
        indent=2,
    )


@mcp.prompt("search-direct-flight")
def direct_flight_prompt(source: str, destination: str) -> str:
    """Prompt template for a direct flight search."""
    return (
        f"Use `search_flights` for {source.upper()} to {destination.upper()} with "
        "`max_stops` set to 0 (minimum-stop itineraries: nonstop where one exists). "
        "Ask for the outbound date if it is missing, and resolve place names with "
        "`search_locations` first."
    )


@mcp.prompt("find-budget-window")
def budget_window_prompt(source: str, destination: str) -> str:
    """Prompt template for a flexible date search."""
    return (
        f"Use `search_dates` for {source.upper()} to {destination.upper()} when the user "
        "gives a date range or asks for the cheapest travel dates (set `duration_days` "
        "for a round trip). If `complete` is false, re-query `pending_dates`. Then call "
        "`search_flights` on the chosen date to show the options."
    )


def run() -> None:
    """Run the MCP server on STDIO."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    run()
