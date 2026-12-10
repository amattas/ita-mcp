# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**ITA Matrix MCP Server**: an MCP server for ITA Matrix airfare search with six read-only tools, over STDIO (`python -m src.server`) or streamable HTTP (`python -m src.server_remote`, with the fleet path-secret auth). Matrix is reached through its public JSON API. Matrix search responses are optionally cached in PostgreSQL (`DATABASE_URL`) or process memory (`CACHE_BACKEND=memory`). Forked from YogevKr/itamx (MIT; keep the LICENSE notice and the README credit intact).

Recorded decisions are in [DECISIONS.md](DECISIONS.md) (treat as final). User documentation: [README.md](README.md) and the Zensical site in `docs/`.

## Layout

```
src/
├── server.py           # FastMCP instance, INSTRUCTIONS, the six tools, resource, prompts (STDIO entry)
├── server_remote.py    # FastAPI HTTP entry: path auth, tarpit, Host/Origin guard, bind checks, health
├── log_redaction.py    # record-factory log redaction of registered secrets (MCP key, hash, DATABASE_URL password)
├── _version.py         # version from package metadata, pyproject.toml fallback
└── services/
    ├── flights.py      # the service layer behind the tools: params models, execute_*(), serializers
    ├── matrix.py       # MatrixClient (HTTPS batch API), Slice, PaxCount, build_search_body
    ├── search_builder.py, request_options.py, validation.py   # request construction and argument checks
    ├── models.py       # response models
    ├── airlines.py + data/   # bundled airline table (no network)
    ├── cache.py        # fleet cache module (copied per repo from calendar-mcp/homeassistant-mcp) + ita tail: CacheTTL, get_cache()
    └── keyfetch.py     # Matrix public web key: env, memory, cache, live fetch, fallback
tests/                  # fixture-based; memory cache backend; postgres cache cases need TEST_DATABASE_URL; test_live_smoke.py runs only with MATRIX_LIVE=1
tests/docs/             # contract tests for the docs publisher (canonical copy shared across repos)
scripts/docs_versioning.py, scripts/publish_versioned_docs.py  # versioned docs (mike) publisher; canonical copies, only the config block in docs_versioning.py is repo-specific
docs/                   # Zensical site; api.md renders src/ via mkdocstrings
Dockerfile              # two-stage python:3.14-slim, pip wheels, uid 1000, CMD python -m src.server_remote
docker-compose.yml      # server only, hardened (read-only root, cap_drop ALL, no volumes); loopback port 8000; DATABASE_URL/CACHE_BACKEND passed through
```

## Commands

All Python runs in the conda env `ita-mcp` (Python 3.14):

```bash
conda run -n ita-mcp pip install -e ".[dev]"     # once
conda run -n ita-mcp pytest -q                   # full suite + coverage floor (pyproject.toml)
conda run -n ita-mcp ruff check .
conda run -n ita-mcp ruff format --check .
conda run -n ita-mcp mypy                        # strict, files = src
conda run -n ita-mcp bandit -q -r src
pip install -r requirements-docs.txt && zensical build --clean --strict   # docs, in a separate env
```

Run the HTTP server locally: `MCP_API_KEY="$(openssl rand -hex 32)" MD5_SALT="$(openssl rand -hex 16)" HOST=127.0.0.1 python -m src.server_remote` (never an example key; without a key the server refuses any non-loopback HOST). Add `CACHE_BACKEND=memory` (or a `DATABASE_URL`) to cache responses.

## Conventions

- **One service layer**: MCP tools call `services.flights.execute_*()` with a params model. Put behaviour there, not in a tool wrapper.
- **MCP tools** are declared in `server.py`; shared parameters are `Annotated` aliases defined once so types, bounds and descriptions cannot drift. Every tool sets `readOnlyHint`/`idempotentHint` and `openWorldHint` (true for Matrix tools, false for `search_airlines`).
- **Errors**: tools return `success: false` with `error`; they never raise.
- **Cache**: `services.cache.get_cache()` returns `CACHE_BACKEND=memory`, else `DATABASE_URL` (PostgreSQL), else None (also None for a `DATABASE_URL` libpq cannot parse or that libpq and urllib read differently); it never raises. `Cache` methods never raise: a database error is logged (rate limited) and the backend backs off 30 s. Matrix error payloads are never cached. Nothing is written to disk. Keep `cache.py` above the "ita-mcp:" tail identical to the siblings' copy (only names and examples differ); port fixes from there.
- **Tests**: TDD, parameterize variations, no network. Matrix responses come from `tests/fixtures/`; anything that would reach `matrix.itasoftware.com` (including the key fetch) is stubbed; the cache is the `use_cache` fixture (`"memory"`, or `"down"`: PostgreSQL over a refusing pool). Servers started in tests bind loopback on a port from binding port 0.
- **Secrets**: never log or return `MCP_API_KEY`, its hash or the `DATABASE_URL` password; register new secrets with `log_redaction.register_secrets`. Docs and examples use placeholders only.

## Gotchas

1. **Single-file pytest runs fail the coverage floor** (`--cov` and `fail_under` come from `pyproject.toml`). Run the full suite, or add `--no-cov`.
2. **`MD5_SALT` is a misnomer**: the auth hash is SHA-256 (`server_remote.compute_api_key_hash`). Compute it from the environment: `printf '%s' "$MD5_SALT$MCP_API_KEY" | shasum -a 256`.
3. **Only `src.server_remote` authenticates.** Serving `src.server:mcp` with any other runner over HTTP is unauthenticated.
4. **`MATRIX_API_KEY` is Matrix's public web key**, not a secret and unrelated to `MCP_API_KEY`.
5. **`show_flight_details` re-runs the search**: its rank is only stable for the same arguments as the `search_flights` call (see `INSTRUCTIONS` in `server.py`).
6. **The cache and the key memo are process-wide**: tests reset them in the autouse `isolated_cache` fixture; call `cache.reset_cache()` after changing `DATABASE_URL` or `CACHE_BACKEND` in a test. `CacheTTL` reads `CACHE_TTL_*` at import: monkeypatch `CacheTTL.SEARCH`/`MATRIX_KEY`, not the environment.
7. **The resource URI is still `resource://itamx-mcp/configuration`**, kept so existing clients do not break.
8. **libpq and urllib split an unencoded `DATABASE_URL` differently** (libpq ends the userinfo at the first `@`, urllib at the last; urllib also stops at `#` and `?`). `get_cache()` registers both readings of the password with log redaction and uses a URI only when both parsers read the same user, password and hosts (query parameters applied) and no `@` follows libpq's userinfo; anything else, or a string libpq cannot parse (`conninfo_to_dict` also raises `UnicodeError`, not only `psycopg.Error`), logs one error and disables the cache. Never log a `DATABASE_URL` part from one parser on the assumption the other agrees.
