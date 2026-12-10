"""Compatibility exports for MCP service tests and adapters."""

from __future__ import annotations

from typing import Any

from itamx.core import (
    AirlineLookupParams,
    DateSearchParams,
    FlightDetailParams,
    FlightSearchParams,
    LookupParams,
    MultiCityLeg,
    MultiCitySearchParams,
)
from itamx.core import (
    execute_airline_lookup as _execute_airline_lookup,
)
from itamx.core import (
    execute_date_search as _execute_date_search,
)
from itamx.core import (
    execute_flight_detail as _execute_flight_detail,
)
from itamx.core import (
    execute_flight_search as _execute_flight_search,
)
from itamx.core import (
    execute_location_lookup as _execute_location_lookup,
)
from itamx.core import (
    execute_multi_city_search as _execute_multi_city_search,
)
from itamx.core import (
    serialize_booking_detail as _serialize_booking_detail,
)
from itamx.core import (
    serialize_solution as _serialize_solution,
)
from itamx.core import (
    sorted_solutions as _sorted_solutions,
)

__all__ = [
    "AirlineLookupParams",
    "DateSearchParams",
    "FlightDetailParams",
    "FlightSearchParams",
    "LookupParams",
    "MultiCityLeg",
    "MultiCitySearchParams",
    "_execute_airline_lookup",
    "_execute_date_search",
    "_execute_flight_detail",
    "_execute_flight_search",
    "_execute_location_lookup",
    "_execute_multi_city_search",
    "_search_dates_from_params",
    "_search_flights_from_params",
    "_serialize_booking_detail",
    "_serialize_solution",
    "_sorted_solutions",
]


def _search_flights_from_params(params: FlightSearchParams) -> dict[str, Any]:
    return _execute_flight_search(params)


def _search_dates_from_params(params: DateSearchParams) -> dict[str, Any]:
    return _execute_date_search(params)
