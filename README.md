# ITA Matrix MCP (itamx)

CLI and MCP server for **ITA Matrix** airfare search — the engine behind Google Flights, Kayak, and most fare research — using its reverse-engineered JSON API. No browser automation, no scraping, ~1-second searches.

Full documentation (getting started, configuration, authentication, tools, deployment, API reference) is in [`docs/`](docs/index.md) and is built with Zensical.

## Features

- **CLI** (`itamx`): fixed-date, flexible-date and multi-city search, itinerary detail, location and airline lookup, a watch loop, an on-disk response cache, and direct El Al award search.
- **MCP server** with six read-only tools, over STDIO (`itamx-mcp`) or streamable HTTP (`itamx-mcp-http`).
- **HTTP API** with dual-factor path authentication, a 30 s tarpit on wrong paths, a Host/Origin guard when keyless (loopback only), and redaction of the secret path from every log record.
- **Container image**: two-stage `python:3.14-slim`, locked dependencies from `uv.lock`, non-root, `tini`, healthcheck on `/app/health`.
- **Python library**: `MatrixClient` and the shared services in `itamx.core`.

## Install

Requirements: Python 3.12 or later. The project's environments use conda (Miniforge):

```bash
conda create -n ita-mcp -c conda-forge python=3.14
conda activate ita-mcp
pip install -e .              # CLI only
pip install -e ".[mcp]"       # with the MCP server
pip install -e ".[dev]"       # with the test and lint toolchain
```

## Commands

### `itamx search` — single round-trip or one-way

```bash
# Round-trip (cheapest first)
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE

# One-way (omit return)
itamx search SOURCE DESTINATION DEPART_DATE

# Premium cabins
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE --cabin BUSINESS
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE --cabin PREMIUM_COACH

# Force airline + transit airport (Matrix routing language)
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE --airlines AIRLINE --via TRANSIT

# Restrict fare classes (RBD)
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE --rbd S,M,H

# Time windows (24-hour, comma-separated for multiple)
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE --out-time 0-6 --ret-time 18-24

# Date flexibility (± N days)
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE --flex 2

# Stops cap (relative to min for the route)
itamx search SOURCE DESTINATION DEPART_DATE --max-stops 0   # nonstop only

# Pax breakdown
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE --adults 2 --children 1 --infants-lap 1

# Show actual fare-class letters (RBD) for cheapest N
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE --detail 5

# Raw routing / commandLine for advanced QPX-style queries
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE --out-routing "AIRLINE+ TRANSIT" --out-cmd "f bc=B|H"

# Currency / point-of-sale (affects which fares are offered)
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE --currency CURRENCY --sales-city SALES_CITY

# Machine-readable
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE --output json | jq '.solutions[0]'
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE --output csv > prices.csv
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE --output raw    # full API response
```

### `itamx elal-awards` — direct EL AL Matmid award search

```bash
# One-time setup from a browser-authenticated Matmid SSO cookie
itamx elal-login --matmid-cookie '...'

# Username/password entrypoint; EL AL currently blocks this before the form
itamx elal-login --username "$ITAMX_ELAL_USERNAME" --password "$ITAMX_ELAL_PASSWORD"

# Save/load credentials from ~/.config/itamx/elal-credentials.json
itamx elal-login --username "$ITAMX_ELAL_USERNAME" --password "$ITAMX_ELAL_PASSWORD" --save-credentials
itamx elal-login

# Browser-assisted login with Playwright and visible Chrome
pip install -e ".[browser]"
itamx elal-browser-login --method manual
itamx elal-browser-login --method password
itamx elal-browser-login --method sms --phone "$ITAMX_ELAL_PHONE"

# Attach to a manually launched Chrome debug profile when Playwright launch is blocked
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --remote-debugging-port=9222 \
  --user-data-dir="$HOME/.config/itamx/elal-cdp-profile"
itamx elal-browser-login --cdp-url http://127.0.0.1:9222 --method manual --timeout 900

# Then search without HAR/runtime capture
itamx elal-awards TLV LON 2026-11-26 2026-12-01 --cabin BUSINESS -o json
itamx elal-matrix TLV LON 2026-11-01 2026-12-31 -o csv

# Advanced: save a booking cookie directly; the CLI mints the bearer token
itamx elal-login --cookie 'BOOKINGSESSION=...; BOOKINGIDENTITY=...'
```

EL AL award search is not a Matrix search. It calls EL AL's own points endpoints
(`booking/search/points/fast`, then outbound/inbound bound reads) and returns
fare-family, RBD, points, taxes, seats-left, and segment data. The reversed
booking flow is: create a BFM bearer session with `rest/session/create`, attach
it as `Authorization: Bearer ...`, and use booking cookies from Matmid SAML SSO
for account identity. `elal-login --username/--password` attempts the Matmid
credential SSO shape first, but the live unauthenticated entrypoint currently
returns Link11 access-denied before serving a password form. It does not bypass
anti-bot, captcha, or MFA. The reliable path is still to save a reusable session
in `~/.config/itamx/elal-session.json` after a browser-authenticated SSO/cookie
handoff. If you opt into credential storage, the CLI writes
`~/.config/itamx/elal-credentials.json` with file mode `0600` and loads it when
`elal-login` is run without `--username`. `elal-browser-login` is the preferred
fallback when raw login is blocked: it opens visible Chrome via Playwright,
optionally fills the password/SMS form, waits for EL AL's own booking app to
create or use a logged-in booking bearer, then saves that session for
`elal-awards`. When EL AL shows a generic Hebrew "try again later" error from a
fresh automation profile, start Chrome yourself with `--remote-debugging-port`
and a non-default `--user-data-dir`, then pass `--cdp-url`; this avoids
Playwright's launch path while keeping a reusable EL AL debug profile. Chrome
136+ ignores remote debugging for the default profile, so `--user-data-dir` is
required. It does not bypass Link11, reCAPTCHA, MFA, or SMS; complete those
normally in the browser when prompted. HAR import is available only as a one-time
migration helper:
`itamx elal-login --import-har capture.har`.

`elal-matrix` scans a departure-date range and returns only saver award buckets:
coach `E`, premium `A`, and business `X`, including EL AL's `nbSeatLeft`
availability count for each fare.

### `itamx flex` — find the cheapest week in a date range

```bash
# Cheapest allowed departure days, overnight outbound via transit, 6-night trip
itamx flex SOURCE DESTINATION START_DATE END_DATE \
    --duration 6 --days SUN,MON \
    --airlines AIRLINE --via TRANSIT --out-time 0-6 --max-stops 1
```

Each candidate departure date is searched in parallel (default 3 concurrent;
`--parallel N` to tune). Output is a price-ranked table.

### `itamx multi` — multi-city / open-jaw

```bash
# Three legs: source → stopover → destination → source
itamx multi \
    --leg SOURCE:STOPOVER:LEG1_DATE \
    --leg STOPOVER:DESTINATION:LEG2_DATE \
    --leg DESTINATION:SOURCE:LEG3_DATE
```

### `itamx lookup` — airport / city autocomplete

```bash
itamx lookup "Tel"          # find IATA codes matching a partial name
itamx lookup "CODE" -o json
```

### `itamx airlines` — IATA ↔ name lookup

```bash
itamx airlines "Airline Name"    # resolve a carrier name
itamx airlines AIRLINE           # resolve an IATA code
itamx airlines "partial name"    # returns matching carriers
itamx airlines --output csv      # full ~986-row mapping
```

The same resolver is plumbed into `--airlines` on `search` / `flex` / `multi` / `show`,
so any of these accept either IATA codes or names:

```bash
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE --airlines "Airline Name"
itamx flex SOURCE DESTINATION START_DATE END_DATE --airlines "Airline Name" --days SUN
```

## Calling itamx from agents / scripts

### Subprocess (any language)

The search and lookup commands (`search`, `flex`, `multi`, `lookup`, `airlines`, `elal-awards`, `elal-matrix`) take `-o json` or `-o csv`; `show` takes `-o json` or `-o raw`.
Status text goes to stderr, so stdout stays a clean parse target:

```bash
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE -o json | jq '.solutions[0].displayTotal'
```

Exit codes: `0` on success, `1` on search failure or no matches.

### MCP server

`itamx` also exposes Matrix search tools over the Model Context Protocol:

```bash
itamx-mcp       # STDIO transport
itamx-mcp-http  # streamable HTTP at http://127.0.0.1:8000/mcp (see below for auth)
```

Claude Desktop style configuration:

```bash
itamx mcp-config
```

```json
{
  "mcpServers": {
    "itamx": {
      "command": "itamx-mcp",
      "args": []
    }
  }
}
```

Available tools (all read-only; every tool except `search_airlines` queries Matrix live,
roughly 15-60 s per query):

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
| `outbound_routing`, `return_routing` | flights, details | Raw Matrix routing language for one slice; replaces the routing built from `airlines`/`via` for that slice (same as the CLI's `--out-routing`/`--ret-routing`); `max_stops` and `booking_codes` still apply. Printable ASCII, at most 200 characters, no line breaks; blank means none |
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
  matches. Each call is a live search: if Matrix's results change between the two
  calls, the rank can land on another itinerary.
- **Errors.** Tools return `success: false` with an `error` message instead of raising.
  `search_dates` returns partial results with `complete: false` and `pending_dates`
  when its deadline passes; `failed_dates` lists dates whose search errored.

The `resource://itamx-mcp/configuration` resource lists the registered tools and the
accepted cabins and sorts. The El Al award commands, `watch` and cache management are
CLI-only.

### HTTP transport and authentication

`itamx-mcp-http` serves MCP over streamable HTTP using the same path-secret scheme as
the sibling MCP servers. There is no OAuth. Only `itamx-mcp-http` applies the
authentication and bind-address checks: serving `itamx.mcp.server:mcp` through any
other runner (for example `fastmcp run ... --transport http --host 0.0.0.0`) is
unauthenticated.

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

| Variable | Default | Notes |
|---|---|---|
| `MCP_API_KEY` | unset | ASCII letters, digits, `-` and `_`; under 16 characters logs a warning, and under 8 the key is not masked in logs (the hash still is). Generate with `openssl rand -hex 32` |
| `MD5_SALT` | empty | Salt for the path hash. Empty means an unsalted hash and logs a warning. Generate with `openssl rand -hex 16` |
| `HOST` | `127.0.0.1` | The container image sets `0.0.0.0`. Surrounding whitespace is trimmed and blank means the default; one pair of brackets around an IPv6 literal is removed (`[::1]` binds `::1`). Without a key: `127.0.0.0/8`, `::1` or `localhost` (any case); `[[::1]]`, IPv4-mapped (`::ffff:127.0.0.1`) and zone-scoped (`::1%lo0`) spellings are refused |
| `PORT` | `8000` | |
| `DEBUG` | `false` | |
| `ITAMX_CACHE_DIR` | `~/.cache/itamx` | The container image uses `/data/cache` |

**Docker.** Export `MCP_API_KEY` and `MD5_SALT` in your shell (for example from a
secrets manager); the commands below pass them through by name, never as values on the
command line:

```bash
docker build -t itamx-mcp:dev .
docker run --rm -p 127.0.0.1:8000:8000 -e MCP_API_KEY -e MD5_SALT itamx-mcp:dev
# or
docker compose up
```

The image installs the exact dependency set pinned in `uv.lock` (hash-checked), and
runs as a non-root user under `tini`, with a healthcheck on `/app/health`.
`docker-compose.yml` requires both variables (it fails fast if either is missing),
publishes `127.0.0.1:8000` only, and runs with a read-only root filesystem. Put a TLS
gateway in front of it.

**Caveats of the path-secret scheme.** The secret is part of the URL, so it appears in
client configurations and in any proxy or gateway access log. Terminate TLS at the
gateway, disable path logging there, and rate-limit at the gateway. Rotate the key and
salt if a URL leaks.

### Python library

`itamx` is also importable directly — no subprocess needed:

```python
from itamx.client import MatrixClient, Slice, PaxCount
from itamx.airlines import resolve, search as airline_search

# Round-trip source → destination through a transit point, with date flex
slices = [
    Slice(origin="SOURCE", destination="DESTINATION", date="DEPART_DATE",
          route_language="AIRLINE TRANSIT AIRLINE"),
    Slice(origin="DESTINATION", destination="SOURCE", date="RETURN_DATE",
          route_language="AIRLINE TRANSIT AIRLINE"),
]

with MatrixClient() as client:
    resp = client.search(slices=slices, cabin="COACH", max_stops=1)
    cheapest = min(
        resp["solutionList"]["solutions"],
        key=lambda s: float(s["displayTotal"][3:]),
    )
    print(cheapest["displayTotal"], cheapest["id"])

    # Drill into fare-class detail
    detail = client.detail(resp, cheapest["id"], slices, cabin="COACH")
    for sl in detail["bookingDetails"]["itinerary"]["slices"]:
        for seg in sl["segments"]:
            print(seg["carrier"]["code"], seg["flight"]["number"],
                  seg["bookingInfos"][0]["bookingCode"])

# Resolve an airline name to its IATA code
print(resolve("Airline Name"))
```

The complete public surface:

| Symbol | Purpose |
|---|---|
| `itamx.client.MatrixClient` | The HTTPS client. Methods: `search()`, `detail()`, `lookup_locations()` |
| `itamx.elal.ElAlAwardClient` | Direct EL AL Matmid award client. Method: `search_awards()` |
| `itamx.client.Slice` | Trip leg dataclass — source/destination/date + filters |
| `itamx.client.PaxCount` | Passenger breakdown |
| `itamx.client.build_search_body` | Compose a search payload without sending it (for inspection / replay) |
| `itamx.elal.build_award_search_body` | Compose an EL AL points-search payload without sending it |
| `itamx.elal.build_booking_session_body` | Compose EL AL's public BFM session-create payload |
| `itamx.elal.bootstrap_elal_session_from_sso` | Exchange a browser-authenticated Matmid SSO cookie for reusable booking headers |
| `itamx.elal.load_elal_credentials` / `save_elal_credentials` | Read/write local Matmid credentials file |
| `itamx.elal.login_with_elal_browser` | Browser-assisted Playwright login/session capture |
| `itamx.elal.login_with_elal_credentials` | Attempt Matmid credential SSO when EL AL serves a static login form |
| `itamx.core.execute_flight_search` | Shared search service used by adapters |
| `itamx.core.execute_flight_detail` | Shared search+detail service with segment/RBD output |
| `itamx.airlines.search(query)` | Substring search, returns ranked list of airline dicts |
| `itamx.airlines.resolve(token)` | Best-effort IATA resolver, returns code or `None` if ambiguous |
| `itamx.airlines.by_iata(code)` | Direct lookup |
| `itamx.airlines.all_airlines()` | The full `~986`-entry table |
| `itamx.models.SearchResponse` | Pydantic model for search response (extra fields preserved) |

## How it works

Matrix's web app is a Google "Alkali" mini-app. Search is a single POST to
`content-alkalimatrix-pa.googleapis.com/batch` wrapping a `/v1/search`
JSON-RPC call in `multipart/mixed`. Auth is just a public API key embedded
in the page — **no OAuth, no session cookies, no anti-bot token required**
for search/summarize calls. Detail (RBD) lookups hit `/v1/summarize` with
the `bookingDetails` summarizer.

## Routing-language cheat sheet

The `--via`, `--airlines` and raw `--out-routing` flags drive Matrix's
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

`--airlines AIRLINE --via TRANSIT` is shorthand for `AIRLINE TRANSIT AIRLINE`.

## Known limits

- `itamx` is not affiliated with Google, ITA Software, or ITA Matrix.
- Matrix rate limits are undocumented; if Google starts requiring the
  `bgProgramResponse` (WAA) token, we'll need to add token handling.
- Time windows that wrap midnight (e.g. 22:00–02:00) need to be expressed as
  two ranges (`--out-time 22-23,0-2`).

## Local development

```bash
conda activate ita-mcp
pip install -e ".[dev]"

pytest -q                 # coverage floor 65%
ruff check . && ruff format --check . && mypy && bandit -q -r src
```

These are the steps of the `Checks` workflow (the fleet `python-ci` on Python 3.14, which also runs actionlint, `pip-audit --strict` and dependency review). Single-file pytest runs fail the coverage floor; add `--no-cov` for a focused run.

`uv.lock` pins the image's dependency set. After changing dependencies in `pyproject.toml`, run `uv lock`; the Docker build fails on a stale lock.

Build the docs in their own environment:

```bash
pip install -r requirements-docs.txt
zensical build --clean --strict
```

## Live smoke tests

CI uses fixtures only. To check the live Matrix API locally:

```bash
ITAMX_LIVE=1 python -m unittest tests.test_live_smoke
```

These tests hit Matrix lookup, search, and detail endpoints and may fail if the
remote service rate-limits or changes response format.

## Re-capturing the API spec

If Matrix changes the request format, run `node /tmp/matrix-cap-node.js` (in
this repo's history) — a Playwright + CDP harness that captures live
request/response bodies for both `/v1/search` and `/v1/summarize`.

## Credits

`itamx` was inspired by [`fli`](https://github.com/punitarani/fli), Punit Arani's
Google Flights CLI and MCP server. `itamx` applies a similar CLI/MCP workflow to
ITA Matrix. `fli` remains a separate MIT-licensed project; no `fli` package code
is vendored here.

## License

MIT License, copyright (c) 2026 YogevKr. See [LICENSE](LICENSE). This repository is maintained from a fork of [YogevKr/itamx](https://github.com/YogevKr/itamx).
