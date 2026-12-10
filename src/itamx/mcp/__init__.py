"""Optional MCP server integration for itamx.

The FastMCP server is available when the ``itamx[mcp]`` extra is installed.
Importing this package without the extra keeps the regular CLI usable.
"""

__all__: list[str]

try:
    from itamx.core import (
        DateSearchParams,
        FlightDetailParams,
        FlightSearchParams,
        LookupParams,
        MultiCitySearchParams,
    )
    from itamx.mcp.server import (
        mcp,
        run,
        search_airlines,
        search_dates,
        search_flights,
        search_locations,
        search_multi_city,
        show_flight_details,
    )
    from itamx.mcp.server_remote import run as run_http
except ModuleNotFoundError:  # the mcp extra is not installed
    __all__ = []
else:
    __all__ = [
        "DateSearchParams",
        "FlightDetailParams",
        "FlightSearchParams",
        "LookupParams",
        "MultiCitySearchParams",
        "mcp",
        "run",
        "run_http",
        "search_airlines",
        "search_dates",
        "search_flights",
        "search_locations",
        "search_multi_city",
        "show_flight_details",
    ]
