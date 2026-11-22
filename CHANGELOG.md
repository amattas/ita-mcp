# Changelog

## Unreleased

- Fixed `sort="price"` (the MCP default), `departureTime` and `arrivalTime` returning no
  results: Matrix only accepts `default` and `duration`, so the client now sends those and
  orders the rest locally. Time sorts request a wider page before truncating to `limit`.
- Matrix error payloads now raise `MatrixAPIError` with the upstream message instead of
  surfacing as an empty success, and are never written to the response cache.
- `search` now honours `--sort` for all five values instead of always ordering by price.
- MCP `search_dates` searches dates concurrently under a 60s deadline, returns partial
  results with `complete: false` and `pending_dates`, records per-date failures in
  `failed_dates`, and accepts only `default`, `price` and `duration` for `sort`.
- MCP tool descriptions now explain that Matrix prices from the origin's point of sale
  unless `sales_city` is passed, and that `currency` overrides the point-of-sale currency.
- Added GitHub Actions CI for lint, tests, compile, locked MCP install, and build.
- Added `itamx mcp-config` for MCP client configuration.
- Added shared Matrix request-building helpers used by both CLI and MCP.
- Added sanitized response fixture tests.
- Replaced the starter package `hello()` with real public exports and version metadata.
- Added core flight service functions and `show_flight_details` MCP tool.
- Added opt-in live smoke tests for Matrix lookup, search, and detail endpoints.

## 0.2.0

- Added `itamx-mcp` and `itamx-mcp-http` MCP entry points.
- Added MCP tools for flight search, date search, location lookup, and airline lookup.
- Added MIT license metadata and README credit for the `fli` project.
