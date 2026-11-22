# Decisions

Project-specific decisions, newest first. Treat each as final unless superseded here.

## 2026-11-22: Point of sale is a caller argument, not a configured default

Matrix prices from the origin's point of sale when no `salesCity` is sent, so a
KEF or CDG origin returns ISK or EUR fares.

- **Decision:** keep `sales_city` and `currency` as optional caller arguments. The
  MCP tool descriptions say that Matrix defaults the point of sale to the origin, so
  the model passes `sales_city` itself when it wants home-market pricing.
- **Rejected:** `ITAMX_SALES_CITY` / `ITAMX_CURRENCY` environment defaults, and any
  hardcoded default city.

## 2026-11-22: MCP `search_dates` sweeps dates concurrently under a deadline

`search_dates` issued one sequential Matrix request per date with a 90s per-request
timeout and no overall bound, so long ranges outlived the MCP client's tool timeout.

- **Decision:** run the per-date requests concurrently and enforce an overall
  deadline. When the deadline passes, return the dates that finished and mark the
  result incomplete rather than failing the whole call.
