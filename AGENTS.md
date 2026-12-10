# ITA Matrix MCP - Agent Development Guide

This document is for AI agents and assistants working in this repository. [CLAUDE.md](CLAUDE.md) holds the layout, commands, conventions and gotchas; read it first. Recorded decisions are in [DECISIONS.md](DECISIONS.md) and are final.

## Project Overview

`itamx` is an ITA Matrix airfare search CLI and a **Model Context Protocol (MCP) server** with six read-only tools. Both front ends call the same service layer in `src/itamx/core.py`.

## Entry Points

| Command | Module | Transport |
|---|---|---|
| `itamx` | `itamx.cli:app` | CLI |
| `itamx-mcp` | `itamx.mcp._entry:run` -> `itamx.mcp.server.run` | STDIO |
| `itamx-mcp-http` | `itamx.mcp._entry:run_http` -> `itamx.mcp.server_remote.run` | Streamable HTTP, path-secret auth, port 8000 |

## Workflows

- **Add or change a tool parameter**: change the params model and `execute_*()` in `core.py` first (test in `tests/test_mcp_service.py`), then the tool signature in `mcp/server.py` (test in `tests/test_mcp_tools.py`), then `docs/tools.md` and the README tool table.
- **Fix a bug**: reproduce it with a failing test against fixtures in `tests/fixtures/`; never call Matrix from a test.
- **Update dependencies**: edit `pyproject.toml`, run `uv lock` (the image installs `uv.lock` with `--locked`), then run the full gate from CLAUDE.md.

## Security

- The HTTP endpoint is `/app/<MCP_API_KEY>/<sha256(MD5_SALT + MCP_API_KEY)>/mcp`; see `docs/authentication.md`. Do not weaken the tarpit, the keyless loopback-only rule, the Host/Origin guard or log redaction in `server_remote.py`.
- Never write real keys anywhere; use `<MCP_API_KEY>`-style placeholders in docs and tests.
