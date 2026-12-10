# Decisions

Project-specific decisions, newest first. Treat each as final unless superseded here.

## 2026-12-10: PostgreSQL cache (fleet module), no Redis

- **Decision:** the Redis cache is replaced by the fleet cache module, copied per repo
  from calendar-mcp/homeassistant-mcp `src/services/cache.py`, per the infra decision
  "Replace Valkey with Postgres-backed caches" (mattas-net-infra DECISIONS.md,
  2026-11-13): `CACHE_BACKEND=memory` selects a process-local cache, otherwise
  `DATABASE_URL` selects PostgreSQL, otherwise nothing is cached. No dual backend:
  `REDIS_URL`, `CACHE_KEY_PREFIX`, the `redis` dependency and the Compose `redis`
  service are removed. Choosing Redis on 2026-12-09 was a mistake, reversed here.
- PostgreSQL: lazy sync psycopg pool, an `UNLOGGED` `cache_entries` table created on
  first connect (pure cache), 30 s backoff after any database error; a cache error
  never fails a tool. Matrix error payloads are still never cached; nothing is written
  to disk.
- `CACHE_TTL_SEARCH` (3600 s) and `CACHE_TTL_MATRIX_KEY` (30 days) keep their names
  as the module's `CacheTTL.SEARCH`/`MATRIX_KEY` (`CACHE_TTL_<NAME>`, the siblings'
  scheme); they are now read once at startup. Keys lose the `ita-mcp:` prefix (each
  service has its own database).
- ita-specific additions live after the copied code in `cache.py`: `CacheTTL`, and the
  process-wide `get_cache()`, which registers the `DATABASE_URL` secrets with log
  redaction (the URL parts as urllib reads them and the password as libpq reads it),
  keeps the warning for a password too short to redact, and logs the backend (database
  host and name only). Fail closed: a URI is used only if libpq and urllib read the
  same user, password and hosts from it (percent-decoded, `user`/`password`/`host`
  query parameters applied, last one wins) and no `@` follows libpq's userinfo (so an
  unencoded `@` in a query value is rejected too); otherwise, and for any string libpq
  cannot parse, `get_cache()` logs one error, returns None and never raises, and the
  URL never reaches a pool. Key/value strings are not compared. ita-mcp still has no
  cache tools.
- Supersedes "Optional Redis cache, nothing on disk" below.

## 2026-12-09: MCP server only; the CLI, El Al and the extension are removed

- **Decision:** the project is an MCP server only. The `itamx` CLI (including `watch`,
  `mcp-config` and cache management), El Al award search and its login flows, and the
  Firefox extension are deleted with their tests, docs and dependencies (typer, rich,
  playwright). The six MCP tools, the resource and the prompts behave as before.
- Supersedes the El Al/`watch`/cache-clearing part of "MCP tool scope" below: those
  features no longer exist rather than being CLI-only.

## 2026-12-09: Sibling flat layout and pip-built image

- **Decision:** the code uses the layout of calendar-mcp and homeassistant-mcp:
  `src/server.py` (STDIO, `python -m src.server`), `src/server_remote.py` (HTTP,
  `python -m src.server_remote`), `src/log_redaction.py`, `src/_version.py` and
  `src/services/`. The distribution is `ita-mcp`, built with hatchling as the `src`
  package, with no console scripts. Python floor `>=3.14`.
- The image builds wheels with pip like the siblings; `uv.lock`, the uv Dependabot
  entry and the Checks `uv lock --check` step are removed. The security floors that
  `uv.lock` used to pin (anyio, cryptography, dnspython, pydantic-settings, PyJWT,
  python-multipart) are explicit lower bounds in `pyproject.toml`.
- Kept from this repository where it is stricter than the siblings: keyless
  loopback-only bind, whole-app Host/Origin guard, pre-bind check, tarpit, record-factory
  log redaction, default `HOST=127.0.0.1` and port 8000.
- Supersedes the `>=3.12` floor and the `mcp` extra in "MCP stack aligned with the
  sibling servers" below.

## 2026-12-09: Optional Redis cache, nothing on disk

- **Superseded** by "PostgreSQL cache (fleet module), no Redis" above (the "nothing on
  disk" part stands).
- **Decision:** with `REDIS_URL` set, Matrix search responses are cached in Redis (JSON,
  key prefix `CACHE_KEY_PREFIX`, default `ita-mcp:`; TTL `CACHE_TTL_SEARCH`, default
  3600 s as the disk cache had). Unset: no caching. The on-disk cache is removed.
- The Matrix web key goes through the same cache (`CACHE_TTL_MATRIX_KEY`, default
  30 days) and is otherwise held in process memory. The container writes nothing to
  disk and runs with a read-only root and no volume.
- A Redis error never fails a tool: it is logged as a warning with the URL credentials
  redacted, the call proceeds uncached, and Redis is skipped for 30 s.
- Sync `redis` client (the Matrix calls are sync). `ITAMX_CACHE_DIR` and
  `ITAMX_NO_CACHE` are removed; `ITAMX_API_KEY` is renamed `MATRIX_API_KEY`.
- **Rejected:** keeping a disk cache fallback; an async client.

## 2026-12-09: Inbound HTTP auth is the sibling path-secret scheme

- **Decision:** `itamx-mcp-http` authenticates with the path-secret scheme used by the
  sibling MCP servers, in its obsidian-mcp variant: MCP is served only at
  `/app/{MCP_API_KEY}/{sha256_hex(MD5_SALT + MCP_API_KEY)}/mcp`, with `/app/health`
  public.
- Without a key, fastmcp's `HostOriginGuardMiddleware` (`mode="strict"`) wraps the
  whole app, inside only the security-headers middleware, and the MCP app's own
  guard is off (`host_origin_protection=False`), so `/app/health` and the 404 handler
  are covered too. With a key there is no guard (a reverse proxy forwards the public
  `Host`) and health is public. This whole-app keyless guard is the fleet standard,
  shared with the sibling servers.
- **Rejected:** OAuth.

## 2026-12-09: Without MCP_API_KEY, HTTP serves only on loopback

- **Decision:** with `MCP_API_KEY` unset, the HTTP server serves unauthenticated
  `/mcp` on a loopback address only and refuses to start on any other bind host.
- This is deliberately stricter than the calendar, homeassistant and obsidian-mcp
  servers.

## 2026-12-09: MCP stack aligned with the sibling servers

- **Superseded in part** by "Sibling flat layout and pip-built image" above (Python
  floor `>=3.14`, no `mcp` extra; the fastmcp floor stands).
- **Decision:** the `mcp` extra uses `fastmcp>=4.2.7` with FastAPI for the HTTP
  transport, as the sibling servers do. The Python floor stays `>=3.12`.
- The floor is 4.2.7, shared by all four sibling servers, because the keyless
  Host/Origin guard relies on `host_origin_protection`, confirmed on 4.2.7 but not
  on 4.1.3.

## 2026-12-09: MCP tool scope

- **Decision:** the MCP server exposes flight, date, multi-city, detail, location and
  airline search only.
- **Excluded:** the El Al award tools (need a login session), `watch` (shells out to a
  command) and cache clearing (not read-only). They remain CLI-only.
- **Superseded in part** by "MCP server only" above: the CLI and these features are
  removed; the tool list stands.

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
