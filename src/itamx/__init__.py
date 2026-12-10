"""Public package exports for itamx."""

from __future__ import annotations

from itamx._version import __version__
from itamx.client import MatrixClient, PaxCount, Slice, build_search_body
from itamx.core import (
    DateSearchParams,
    FlightDetailParams,
    FlightSearchParams,
    execute_date_search,
    execute_flight_detail,
    execute_flight_search,
)

__all__ = [
    "DateSearchParams",
    "FlightDetailParams",
    "FlightSearchParams",
    "MatrixClient",
    "PaxCount",
    "Slice",
    "__version__",
    "build_search_body",
    "execute_date_search",
    "execute_flight_detail",
    "execute_flight_search",
]
