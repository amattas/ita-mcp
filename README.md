# ITA Matrix MCP Server

An MCP server for **ITA Matrix** airfare search, the engine behind Google Flights, Kayak and most fare research. It calls Matrix's reverse-engineered JSON API directly: no browser automation, no scraping.

Full documentation (getting started, configuration, authentication, tools, deployment, API reference) is in [`docs/`](docs/index.md) and is built with Zensical.

## Features

- **Six read-only MCP tools**: fixed-date, flexible-date and multi-city search, itinerary detail, location lookup and airline lookup.
- **Two transports**: STDIO (`python -m src.server`) and streamable HTTP (`python -m src.server_remote`).
- **HTTP API** with dual-factor path authentication, a 30 s tarpit on wrong paths, a Host/Origin guard when keyless (loopback only), and redaction of the secret path from every log record.
- **Optional cache**: with `DATABASE_URL` (PostgreSQL) or `CACHE_BACKEND=memory` set, repeated identical searches within an hour are answered from the cache. A database outage never fails a tool call. Nothing is written to disk.
- **Container image**: `python:3.14-slim`, non-root, read-only root filesystem in Compose, healthcheck on `/app/health`.

## Quick Start

### Local stdio server for Claude Desktop

Requirements: Python 3.14. The project's environments use conda (Miniforge):

```bash
conda create -n ita-mcp -c conda-forge python=3.14
conda activate ita-mcp
pip install -e .
```

Then add this to your Claude Desktop config file:

**macOS**: `~/Library/Application Support/Claude/claude_desktop_config.json`
**Windows**: `%APPDATA%\Claude\claude_desktop_config.json`

```json
{
  "mcpServers": {
    "ita-matrix": {
      "command": "/path/to/your/environment/bin/python",
      "args": ["-m", "src.server"]
    }
  }
}
```

`python -m src.server` speaks stdio only and opens no network port. No configuration is
required; set `CACHE_BACKEND=memory` (or `DATABASE_URL`) in `env` to cache responses.

### HTTP server in Docker

```bash
export MCP_API_KEY="$(openssl rand -hex 32)" MD5_SALT="$(openssl rand -hex 16)"
export CACHE_BACKEND=memory   # or DATABASE_URL from your secrets manager
docker compose up --build
```

In practice export the values from your secrets manager so they survive restarts.
Compose starts the server alone; it stops before starting anything if `MCP_API_KEY` or
`MD5_SALT` is unset or empty. The server publishes `127.0.0.1:8000` only; put a TLS gateway
in front of it and point an MCP client at the authenticated URL described in
[Authentication](#authentication).

## Configuration

### Environment Variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `DATABASE_URL` | No | unset | PostgreSQL URL of the response cache, e.g. `postgresql://ita_mcp:<password>@<host>:5432/ita_mcp?sslmode=require`. Unset (and no `CACHE_BACKEND`): no caching. Percent-encode special characters in the user name, password and query values (`@` as `%40`, `/` as `%2F`, `#` as `%23`, `?` as `%3F`, `%` as `%25`, `[`/`]` as `%5B`/`%5D`): a URL that libpq and URL parsers read differently, or with an `@` after the one ending the user name and password (an unencoded `@` in a query value included), disables the cache with one error, as does a string libpq cannot parse. The URL and password are redacted from every log record; a password under 8 characters cannot be (startup warns) |
| `CACHE_BACKEND` | No | unset | `memory` for a process-local cache (local development); takes precedence over `DATABASE_URL` |
| `CACHE_TTL_SEARCH` | No | `3600` | Seconds an identical Matrix search is answered from the cache; `0` disables response caching |
| `CACHE_TTL_MATRIX_KEY` | No | `2592000` (30 days) | Seconds the Matrix public web key is kept in the cache; `0` keeps it out of the cache |
| `MATRIX_API_KEY` | No | fetched | Matrix's public web key (not a secret; every visitor's browser receives it). Unset: fetched from matrix.itasoftware.com once per process, with a bundled fallback |
| `MCP_API_KEY` | HTTP server: yes, unless `HOST` is loopback | unset | Path-secret key; see [Authentication](#authentication). ASCII letters, digits, `-` and `_`; under 16 characters logs a warning, and under 8 the key is not masked in logs (the hash still is). Generate with `openssl rand -hex 32` |
| `MD5_SALT` | No | empty | Salt for the path hash (SHA-256; the name is historical). Empty means an unsalted hash and logs a warning. Generate with `openssl rand -hex 16` |
| `HOST` | No | `127.0.0.1` | Address the HTTP server binds; the container image sets `0.0.0.0`. Surrounding whitespace is trimmed and blank means the default; one pair of brackets around an IPv6 literal is removed (`[::1]` binds `::1`). Without a key: `127.0.0.0/8`, `::1` or `localhost` (any case); `[[::1]]`, IPv4-mapped (`::ffff:127.0.0.1`) and zone-scoped (`::1%lo0`) spellings are refused |
| `PORT` | No | `8000` | Port the HTTP server binds (1-65535); the image's health check follows it |
| `DEBUG` | No | `false` | Debug logging |

### Caching

`CACHE_BACKEND=memory` selects a process-local cache; otherwise a set `DATABASE_URL`
selects PostgreSQL; with neither, every search goes to Matrix. With a cache, a
`/v1/search` request body identical to one made within `CACHE_TTL_SEARCH` seconds is
answered from it (key `search:<sha256 of the body>`, JSON value). Matrix error payloads
are never cached. Detail and location lookups are not cached; `show_flight_details`
re-runs its search, so that search can be a cache hit.

The PostgreSQL backend connects lazily and creates an `UNLOGGED` table, `cache_entries`,
on first use (the database user needs `CREATE` on schema `public`). If the database is
unreachable or returns an error, the server logs it, runs the search against Matrix, and
does not try the database again for 30 seconds. Tools never fail because of the cache.
See [Configuration](docs/configuration.md#the-postgresql-backend).

## Authentication

`python -m src.server_remote` serves MCP over streamable HTTP using the same path-secret
scheme as the sibling MCP servers. There is no OAuth. Only `src.server_remote` applies the
authentication and bind-address checks: serving `src.server:mcp` through any other runner
(for example `fastmcp run ... --transport http --host 0.0.0.0`) is unauthenticated.

**With a key (any non-loopback deployment).** Set `MCP_API_KEY` and `MD5_SALT`. The
endpoint is:

```text
https://<host>/app/<MCP_API_KEY>/<HASH>/mcp
```

where `<HASH>` is the hex SHA-256 of `MD5_SALT` followed by `MCP_API_KEY` (despite
the variable name, no MD5 is involved):

```bash
printf '%s' "$MD5_SALT$MCP_API_KEY" | shasum -a 256
```

The URL has no trailing slash; `/mcp/` returns 404. A wrong key or hash anywhere under
`/app/` gets an empty 404 after a 30 s delay, and the server logs the source IP but
never the path.

**Without a key (local only).** The server is unauthenticated at
`http://127.0.0.1:8000/mcp` and serves only on loopback. A Host/Origin guard covers
every path, `/app/health` and unknown paths included: a `Host` that is not loopback
or the bound address gets 421, and a foreign or `null` `Origin` gets 403. A
non-loopback `HOST` without a key refuses to start (exit 1). With a key there is no
Host/Origin guard, so a reverse proxy can forward the public `Host`.

`GET /app/health` is public (without a key, behind the guard above) and returns the
status, server name and version.

Before logging the endpoint the server test-binds every address `HOST` resolves to
on `PORT`; if one cannot be bound (address not configured, port in use, name that
does not resolve) it exits 1 with `Cannot listen on HOST=... PORT=...: <reason>`.

**Caveats of the path-secret scheme.** The secret is part of the URL, so it appears in
client configurations and in any proxy or gateway access log. Terminate TLS at the
gateway, disable path logging there, and rate-limit at the gateway. Rotate the key and
salt if a URL leaks.

## Deployment

```bash
docker build -t ita-mcp:dev .
docker run --rm -p 127.0.0.1:8000:8000 -e MCP_API_KEY -e MD5_SALT -e DATABASE_URL ita-mcp:dev
```

The commands pass the secrets through by name, never as values on the command line. The
image builds wheels with pip, runs `python -m src.server_remote` as a non-root user
(uid 1000), listens on 8000 and has a healthcheck on `/app/health`.

`docker-compose.yml` runs the server with a read-only root filesystem, a `/tmp` tmpfs,
no capabilities and `no-new-privileges`; it passes `DATABASE_URL` and `CACHE_BACKEND`
through from the shell. The container writes nothing to disk.

## Available MCP Tools

All tools are read-only; every tool except `search_airlines` queries Matrix live,
roughly 15-60 s per query.

| Tool | Purpose |
|---|---|
| `search_flights` | Price one-way or round-trip itineraries on fixed dates |
| `show_flight_details` | Expand one `search_flights` result (by 1-based `rank`) into segments, booking classes and aircraft |
| `search_dates` | Find the cheapest departure dates in a range (one Matrix search per date, ~60 s deadline) |
| `search_multi_city` | Price a multi-city or open-jaw itinerary of 2 to 6 legs in travel order (Matrix's own limit is undocumented; 6 is enforced) |
| `search_locations` | Look up IATA city and airport codes by name (Matrix autocomplete) |
| `search_airlines` | Resolve airline names to IATA codes from the bundled table (no network) |

Parameters shared by the search tools have the same meaning everywhere:

| Parameter | Tools | Notes |
|---|---|---|
| `source`, `destination` | flights, details, dates | IATA airport or city code; comma-separate several (`JFK,EWR`) |
| `cabin` | all searches | `COACH`, `PREMIUM_COACH`, `BUSINESS`, `FIRST` (case-insensitive) |
| `max_stops` | all searches | Extra stops beyond the route minimum; `0` = minimum-stop only |
| `airlines`, `via` | flights, details, dates (`airlines` also multi-city) | Carrier codes or names; connection airport for both directions |
| `outbound_routing`, `return_routing` | flights, details | Raw Matrix routing language for one slice; replaces the routing built from `airlines`/`via` for that slice; `max_stops` and `booking_codes` still apply. Printable ASCII, at most 200 characters, no line breaks; blank means none |
| `outbound_time`, `return_time` | flights, details, dates | Departure windows, `6-12` or `0-6,18-23` |
| `booking_codes` | flights, details, dates | RBDs applied to every slice, one letter A-Z each, e.g. `["Y"]`; anything else is rejected |
| `flex_days` | flights, details | ± days around each date (0-7) |
| `max_duration_hours` | flights, details | Local post-filter on total itinerary time over the first 100 solutions Matrix returns; applied before `limit` and `rank` |
| `adults`, `seniors`, `youths`, `children`, `infants_in_seat`, `infants_in_lap` | all searches | Passenger mix (adults 1-9, others 0-9); `infants_in_lap` at most `adults + seniors` |
| `sales_city`, `currency` | all searches | Point of sale and display currency (see below) |
| `sort` | all searches | `price`/`default` (cheapest first), `duration`, `departureTime`, `arrivalTime` (the time sorts order the 100 cheapest solutions locally); `search_dates` accepts only the first three |

Conventions the server also states in its MCP `instructions`:

- **Point of sale.** Matrix prices from the origin's market unless `sales_city` is
  passed, so a KEF origin is priced in ISK. Pass the traveller's home city for
  home-market fares; `currency` only changes the display currency.
- **Expanding a result.** `show_flight_details` re-runs the search, so call it with
  exactly the arguments of the `search_flights` call whose result you are expanding
  (its `limit` does not matter): `rank` N is that search's Nth solution for any limit.
  Time sorts and `max_duration_hours` always work over the same first 100 solutions
  Matrix returns, so they can return fewer than `limit` even when Matrix has more
  matches. Each call is a live search unless the cache answers it: if Matrix's results
  change between the two calls, the rank can land on another itinerary.
- **Errors.** Tools return `success: false` with an `error` message instead of raising.
  `search_dates` returns partial results with `complete: false` and `pending_dates`
  when its deadline passes; `failed_dates` lists dates whose search errored.

The `resource://itamx-mcp/configuration` resource lists the registered tools and the
accepted cabins and sorts (its URI is unchanged from earlier releases so existing clients
keep working).

### Routing-language cheat sheet

`via`, `airlines` and the raw `outbound_routing`/`return_routing` drive Matrix's
[RouteLanguage](https://en.wikipedia.org/wiki/QPX_(software)) (a remnant of
the QPX engine):

| Token | Meaning |
|---|---|
| `TRANSIT` | itinerary may transit that airport |
| `TRANSIT+` | itinerary must transit that airport |
| `AIRLINE` | should include that airline |
| `AIRLINE+` | must use that airline |
| `(AIRLINE1\|AIRLINE2)+` | must use one of those airlines |
| `AIRLINE TRANSIT AIRLINE` | force that airline through that transit point |

`airlines: AIRLINE, via: TRANSIT` is shorthand for `AIRLINE TRANSIT AIRLINE`.

## How it works

Matrix's web app is a Google "Alkali" mini-app. Search is a single POST to
`content-alkalimatrix-pa.googleapis.com/batch` wrapping a `/v1/search`
JSON-RPC call in `multipart/mixed`. Auth is just a public API key embedded
in the page — **no OAuth, no session cookies, no anti-bot token required**
for search/summarize calls. Detail (RBD) lookups hit `/v1/summarize` with
the `bookingDetails` summarizer.

## Known limits

- This project is not affiliated with Google, ITA Software, or ITA Matrix.
- Matrix rate limits are undocumented; if Google starts requiring the
  `bgProgramResponse` (WAA) token, we'll need to add token handling.
- Time windows that wrap midnight (e.g. 22:00–02:00) need to be expressed as
  two ranges (`22-23,0-2`).

## Development

```bash
conda activate ita-mcp
pip install -e ".[dev]"

pytest -q                 # coverage floor from pyproject.toml
ruff check . && ruff format --check . && mypy && bandit -q -r src
```

These are the steps of the `Checks` workflow (the fleet `python-ci` on Python 3.14, which
also runs actionlint, `pip-audit --strict` and dependency review). Tests are hermetic:
Matrix responses come from fixtures and the cache is the memory backend. The PostgreSQL
cache tests run only with `TEST_DATABASE_URL` pointing at a scratch database (see
[Getting Started](docs/getting-started.md#tests-and-lint)). Single-file pytest runs fail
the coverage floor; add `--no-cov` for a focused run.

Build the docs in their own environment:

```bash
pip install -r requirements-docs.txt
zensical build --clean --strict
```

### Live smoke tests

CI uses fixtures only. To check the live Matrix API locally:

```bash
MATRIX_LIVE=1 python -m unittest tests.test_live_smoke
```

These tests hit Matrix lookup, search, and detail endpoints and may fail if the
remote service rate-limits or changes response format.

## Credits

This server started as a fork of [`itamx`](https://github.com/YogevKr/itamx) by YogevKr,
a CLI and MCP server for ITA Matrix; the Matrix client, search building and tools come
from it. `itamx` was itself inspired by [`fli`](https://github.com/punitarani/fli), Punit
Arani's Google Flights CLI and MCP server; no `fli` package code is vendored here.

## License

MIT License, copyright (c) 2026 YogevKr. See [LICENSE](LICENSE). This repository is maintained from a fork of [YogevKr/itamx](https://github.com/YogevKr/itamx).
