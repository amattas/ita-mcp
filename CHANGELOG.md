# Changelog

## Unreleased

- Fix every Matrix search and detail request failing with `Unknown name
  "internalUser" at 'inputs': Cannot find field.`: Matrix removed the field from its
  request schema, so `search_flights`, `search_dates`, `search_multi_city` and
  `show_flight_details` returned `success: false`. The field is no longer sent.

## 0.4.0

- **Breaking:** the Redis cache is replaced by the fleet PostgreSQL cache (the cache
  module shared with calendar-mcp and homeassistant-mcp). `REDIS_URL` and
  `CACHE_KEY_PREFIX` are removed. Set `DATABASE_URL` (for example
  `postgresql://<user>:<password>@<host>:5432/ita_mcp?sslmode=require`) to cache in
  PostgreSQL, or `CACHE_BACKEND=memory` for a process-local cache; with neither,
  nothing is cached. On first connect the server creates an `UNLOGGED` table
  `cache_entries` (the database user needs `CREATE` on schema `public`). A database
  outage or error never fails a tool. `CACHE_TTL_SEARCH` and `CACHE_TTL_MATRIX_KEY`
  keep their meaning and defaults but are read once at startup. Cache keys lose the
  `ita-mcp:` prefix.
- `docker-compose.yml` drops the `redis` service and `REDIS_PASSWORD`; it passes
  `DATABASE_URL` and `CACHE_BACKEND` through. The `redis` dependency is replaced by
  `psycopg[binary,pool]`.
- Percent-encode special characters in the `DATABASE_URL` user name, password and
  query values. A URL that libpq and URL parsers read differently (user name, password
  or hosts), or with an `@` after the one ending the user name and password (an
  unencoded `@` in a query value included), could put part of the password in the host
  or another logged value: the server logs one error and disables the cache without
  connecting. So does a string libpq cannot parse, including a `%` escape that is not
  UTF-8 (this no longer stops the server). The password is redacted from logs as
  libpq reads it and as URL parsers read it.
- The coverage floor is lowered from 89% to 86%: the copied cache module carries fleet
  API that ita-mcp does not call (statistics, `cache_aside` invalidation), which is
  not tested here, and its PostgreSQL paths run only when `TEST_DATABASE_URL` points
  at a scratch database.

## 0.3.0

- **Breaking:** the project is an MCP server only. The `itamx` CLI (every command,
  including `watch`, `mcp-config` and `cache`), El Al award search and its login flows,
  and the Firefox extension are removed, with the `typer`, `rich` and `playwright`
  dependencies and the `browser`/`all` extras. The six MCP tools, the resource and the
  prompts are unchanged.
- **Breaking:** sibling flat layout. The distribution is `ita-mcp`; the `itamx-mcp` and
  `itamx-mcp-http` console scripts and the `mcp` extra are gone: run
  `python -m src.server` (STDIO) or `python -m src.server_remote` (HTTP, the image's
  command). Python 3.14 is required. The image is built with pip (no `uv.lock`, no
  `tini`) and no longer needs a `/data` volume.
- **Breaking:** the on-disk cache is replaced by an optional Redis cache. Set
  `REDIS_URL` to cache Matrix search responses (`CACHE_TTL_SEARCH`, default 3600 s) and
  the Matrix web key (`CACHE_TTL_MATRIX_KEY`, default 30 days; 0 disables either) under
  `CACHE_KEY_PREFIX` (default `ita-mcp:`); unset, nothing is cached. A Redis outage or
  error never fails a tool. `ITAMX_CACHE_DIR` and `ITAMX_NO_CACHE` are removed,
  `ITAMX_API_KEY` is renamed `MATRIX_API_KEY`, and `ITAMX_LIVE` (live smoke tests) is
  renamed `MATRIX_LIVE`. `docker-compose.yml` adds a hardened `redis` service.
- The coverage floor is raised from 65% to 89%.
- Fleet standards: `Checks`, `Release`, `Docs` and `Rebuild Docker Image` workflows
  replace `ci.yml`; Dependabot, CODEOWNERS, ruff (line length 88), strict mypy, bandit
  and a 65% coverage floor; a versioned Zensical documentation site in `docs/`.
- `itamx flex` no longer crashes when a date's search fails with an empty error
  message; the date is listed without a price and with the exception type where the
  error message would be.
- `__version__` falls back to `pyproject.toml` instead of `0.0.0` when the package is
  not installed.
- `itamx-mcp-http` now uses path-secret authentication: with `MCP_API_KEY` (and
  `MD5_SALT`) set, MCP is served only at `/app/<key>/<hash>/mcp`; without a key it
  serves `/mcp` on loopback only and refuses any other bind address. `/app/health` is
  public. Added a Dockerfile and `docker-compose.yml`. The `mcp` extra now requires
  `fastmcp>=4.2.7` and FastAPI.
- New MCP tool `search_multi_city` for multi-city and open-jaw itineraries (two or more
  structured legs), with the same result shape as `search_flights`.
- MCP `search_flights`, `show_flight_details` and `search_dates` accept the full
  passenger mix (`seniors`, `youths`, `children`, `infants_in_seat`, `infants_in_lap`)
  and `booking_codes` (RBDs, applied to every slice). `search_dates` also accepts
  `return_time`.
- MCP `search_flights` and `show_flight_details` accept `outbound_routing` /
  `return_routing` (raw Matrix routing language, replacing the `airlines`/`via` routing
  for that slice, as the CLI does), `max_duration_hours` (post-filter applied before
  `limit` and `rank`), and `show_flight_details` accepts `flex_days`.
- MCP server publishes `instructions` (tool selection, point of sale, result and error
  conventions); shared parameters are defined once with format, allowed values and an
  example; `cabin`, `sort` and weekday inputs are enums in the tool schema (cabin and
  weekdays stay case-insensitive). Matrix-backed tools carry `openWorldHint`.
- MCP `search_airlines` returns `success: false` with `error` instead of raising.
- The `resource://itamx-mcp/configuration` resource lists the registered tools instead
  of a hand-kept list, and no longer exposes an HTTP endpoint URL.
- MCP `show_flight_details` rank N is now the Nth `search_flights` solution for every
  search `limit` (1-100): time sorts and `max_duration_hours` always fetch the same
  100-solution Matrix page instead of one sized by `limit` or `rank`. `rank` is capped
  at 100, like `limit`.
- Input validation (MCP and CLI): booking codes must be single letters A-Z (an RBD
  such as `Y f bc=X` was spliced into Matrix's command line); raw routing must be
  printable ASCII of at most 200 characters, and blank routing falls back to
  `airlines`/`via`; lap infants cannot exceed adults plus seniors; multi-city leg dates
  must be in travel order. MCP `search_multi_city` accepts at most 6 legs. The CLI
  reports these as usage errors (exit 2) for `itamx search` (`--rbd`, `--out-routing`,
  `--ret-routing`, `--infants-lap`) and `itamx multi --leg` (leg dates are now parsed
  locally as YYYY-MM-DD).
- `itamx-mcp-http` redacts the API key and hash from every log record when the record
  is created (a LogRecord factory), so loggers that do not propagate to the root
  (FastMCP's) and handlers added after startup are covered. Redaction never drops a
  record over an argument's type (unhashable values, a message whose `__str__`
  raises), masks dictionaries by content rather than by a `path` key (only ASGI
  scopes keep the path allowlist), and covers `stack_info`. A key under 8 characters
  is not masked (it would rewrite ordinary words); the short-key warning says so, and
  the hash is always masked.
- `itamx-mcp-http` normalises `HOST` once, before the loopback check, the bind and
  the logged URLs: surrounding whitespace is trimmed (blank means the default),
  `[::1]` binds `::1`, `LOCALHOST` binds `localhost`, and logged IPv6 URLs are
  bracketed (`http://[::1]:8000/mcp`). Without a key, `[[::1]]`, `::ffff:127.0.0.1`
  and zone-scoped `::1%lo0` are refused (exit 1) instead of passing the check and
  failing in uvicorn (exit 3).
- `itamx-mcp-http` without a key applies the Host/Origin guard to the whole app, not
  only to `/mcp`: `/app/health` and unknown paths now also answer a non-loopback
  `Host` with 421 and a foreign or `null` `Origin` with 403. With a key there is
  still no guard and health stays public.
- `itamx-mcp-http` test-binds every address `HOST` resolves to on `PORT` before
  logging the endpoint or starting uvicorn. An address no interface carries (for
  example `127.0.0.2` on macOS), a port in use, a name that does not resolve or a DNS
  label over 63 characters now exits 1 with `Cannot listen on HOST=... PORT=...:
  <reason>` and no traceback.
- The Docker image installs the dependency set locked in `uv.lock` (`uv sync --locked`,
  hash-checked) instead of resolving `.[mcp]` at build time.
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
