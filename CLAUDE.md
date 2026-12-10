# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**itamx**: ITA Matrix airfare search as a CLI (`itamx`), an MCP server (`itamx-mcp` over STDIO, `itamx-mcp-http` over streamable HTTP with the fleet path-secret auth) and a Python library. Matrix is reached through its public JSON API; El Al award search is CLI-only. Forked from YogevKr/itamx (MIT; keep the LICENSE notice intact).

Recorded decisions are in [DECISIONS.md](DECISIONS.md) (treat as final). User documentation: [README.md](README.md) and the Zensical site in `docs/`.

## Layout

```
src/itamx/
├── cli.py              # Typer app: every `itamx` command (search, flex, multi, show, El Al, watch, cache, ...)
├── core.py             # shared services behind the CLI and MCP: params models, execute_*(), serializers
├── client.py           # MatrixClient (HTTPS batch API), Slice, PaxCount, build_search_body
├── search_builder.py, request_options.py, validation.py   # request construction and argument checks
├── models.py, render.py, fleet_hints.py                   # response models and CLI rendering
├── airlines.py + data/ # bundled airline table (no network)
├── cache.py, keyfetch.py   # on-disk response cache; Matrix public web key resolution
├── elal.py             # El Al Matmid award client and login flows (CLI only)
├── _version.py         # version from metadata, pyproject.toml fallback
└── mcp/
    ├── server.py       # FastMCP instance, INSTRUCTIONS, the six tools, resource, prompts (STDIO entry)
    ├── server_remote.py    # FastAPI HTTP entry: path auth, tarpit, Host/Origin guard, log redaction, health
    ├── service.py      # compatibility re-exports of core for tests/adapters
    └── _entry.py       # console-script wrappers that report a missing `mcp` extra
tests/                  # fixture-based; test_live_smoke.py runs only with ITAMX_LIVE=1
tests/docs/             # contract tests for the docs publisher (canonical copy shared across repos)
scripts/docs_versioning.py, scripts/publish_versioned_docs.py  # versioned docs (mike) publisher; canonical copies, only the config block in docs_versioning.py is repo-specific
docs/                   # Zensical site; api.md renders src/itamx via mkdocstrings
extension/firefox/      # browser extension (separate; not part of the package or image)
Dockerfile              # two-stage python:3.14-slim, `uv sync --locked` from uv.lock, tini, uid 1000
docker-compose.yml      # local run, hardened (read-only root, cap_drop ALL, loopback port)
```

## Commands

All Python runs in the conda env `ita-mcp` (Python 3.14):

```bash
conda run -n ita-mcp pip install -e ".[dev]"     # once
conda run -n ita-mcp pytest -q                   # full suite + coverage floor (65%)
conda run -n ita-mcp ruff check .
conda run -n ita-mcp ruff format --check .
conda run -n ita-mcp mypy                        # strict, files = src
conda run -n ita-mcp bandit -q -r src
pip install -r requirements-docs.txt && zensical build --clean --strict   # docs, in a separate env
```

`uv.lock` is the image's lock file only (CI installs `.[dev]` with pip). After changing dependencies in `pyproject.toml`, run `uv lock` so the Docker build (`uv sync --locked`) still passes.

Run the HTTP server locally: `MCP_API_KEY="$(openssl rand -hex 32)" MD5_SALT="$(openssl rand -hex 16)" HOST=127.0.0.1 itamx-mcp-http` (never an example key; without a key the server refuses any non-loopback HOST).

## Conventions

- **One service layer**: CLI commands and MCP tools both call `itamx.core.execute_*()` with a params model. Put behaviour there, not in a tool wrapper.
- **MCP tools** are declared in `mcp/server.py`; shared parameters are `Annotated` aliases defined once so types, bounds and descriptions cannot drift. Every tool sets `readOnlyHint`/`idempotentHint` and `openWorldHint` (true for Matrix tools, false for `search_airlines`).
- **Errors**: tools return `success: false` with `error`; they never raise. The CLI reports `ValueError` as a usage error, so keep `ValueError` for bad input there.
- **Tests**: TDD, parameterize variations, no network. Matrix responses come from `tests/fixtures/`; anything that would reach `matrix.itasoftware.com` (including the key fetch) is stubbed. Servers started in tests bind loopback on a port from binding port 0.
- **Secrets**: never log or return `MCP_API_KEY` or its hash; `server_remote` redacts them from every log record. Docs and examples use placeholders only.

## Gotchas

1. **Single-file pytest runs fail the coverage floor** (`--cov` and `fail_under` come from `pyproject.toml`). Run the full suite, or add `--no-cov`.
2. **`MD5_SALT` is a misnomer**: the auth hash is SHA-256 (`server_remote.compute_api_key_hash`). Compute it from the environment: `printf '%s' "$MD5_SALT$MCP_API_KEY" | shasum -a 256`.
3. **Only `itamx-mcp-http` authenticates.** Serving `itamx.mcp.server:mcp` with any other runner over HTTP is unauthenticated.
4. **`ITAMX_API_KEY` is Matrix's public web key**, not a secret and unrelated to `MCP_API_KEY`.
5. **`show_flight_details` re-runs the search**: its rank is only stable for the same arguments as the `search_flights` call (see `INSTRUCTIONS` in `mcp/server.py`).
6. **`watch --on-change` runs a shell command by design** (CLI only, the user's own argument); the `nosec` markers in `cli.py` record why.
