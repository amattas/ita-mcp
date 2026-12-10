# ITA Matrix MCP - Agent Development Guide

This document is for AI agents and assistants working in this repository. [CLAUDE.md](CLAUDE.md) holds the layout, commands, conventions and gotchas; read it first. Recorded decisions are in [DECISIONS.md](DECISIONS.md) and are final.

## Project Overview

An ITA Matrix airfare search **Model Context Protocol (MCP) server** with six read-only tools. The tools in `src/server.py` call the service layer in `src/services/flights.py`, which uses the Matrix client in `src/services/matrix.py` and the optional PostgreSQL/memory cache in `src/services/cache.py` (the fleet cache module, copied per repo).

## Entry Points

| Command | Module | Transport |
|---|---|---|
| `python -m src.server` | `src.server.run` | STDIO |
| `python -m src.server_remote` | `src.server_remote.run` | Streamable HTTP, path-secret auth, port 8000 (the image's CMD) |

## Environment

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Optional PostgreSQL response cache. Percent-encode special characters in the user name, password and query values; a URL that libpq and urllib read differently, or with a stray `@` (a query value included), disables the cache. Its password is redacted from logs (8 characters or more) |
| `CACHE_BACKEND` | `memory` for a process-local cache; takes precedence over `DATABASE_URL`. Neither set: no caching |
| `CACHE_TTL_SEARCH`, `CACHE_TTL_MATRIX_KEY` | Cache TTLs (3600 s, 30 days; 0 disables either) |
| `MATRIX_API_KEY` | Matrix's public web key; fetched when unset |
| `MCP_API_KEY`, `MD5_SALT`, `HOST`, `PORT`, `DEBUG` | HTTP server; see `docs/configuration.md` |

## Workflows

- **Add or change a tool parameter**: change the params model and `execute_*()` in `services/flights.py` first (test in `tests/test_flights.py`), then the tool signature in `server.py` (test in `tests/test_server.py`), then `docs/tools.md` and the README tool table.
- **Fix a bug**: reproduce it with a failing test against fixtures in `tests/fixtures/`; never call Matrix or a real database from a test (the PostgreSQL cache cases run only with `TEST_DATABASE_URL`).
- **Add an environment variable**: read it where it is used, document it in `docs/configuration.md`, the README table and the table above; if it can hold a secret, register it with `log_redaction.register_secrets`.
- **Update dependencies**: edit `pyproject.toml`, reinstall `.[dev]`, then run the full gate from CLAUDE.md.

## Security

- The HTTP endpoint is `/app/<MCP_API_KEY>/<sha256(MD5_SALT + MCP_API_KEY)>/mcp`; see `docs/authentication.md`. Do not weaken the tarpit, the keyless loopback-only rule, the Host/Origin guard, the bind checks or log redaction in `server_remote.py` and `log_redaction.py`.
- Never write real keys anywhere; use `<MCP_API_KEY>`-style placeholders in docs and tests.
