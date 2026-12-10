# Getting Started

This guide installs `itamx`, runs a first search from the CLI and connects an MCP client.

## Install

Requirements: Python 3.12 or later. The project's own environments use conda (Miniforge).

```bash
conda create -n ita-mcp -c conda-forge python=3.14
conda activate ita-mcp
pip install -e ".[mcp]"        # CLI and MCP server
pip install -e ".[dev]"        # plus the test and lint toolchain
```

The optional `browser` extra (`pip install -e ".[browser]"`) adds Playwright for `itamx elal-browser-login`.

## First search

```bash
itamx search SOURCE DESTINATION DEPART_DATE RETURN_DATE
itamx search SOURCE DESTINATION DEPART_DATE --max-stops 0 -o json
itamx flex SOURCE DESTINATION START_DATE END_DATE --duration 6 --days SUN,MON
itamx lookup "reykja"
itamx airlines "lufthansa"
```

The search and lookup commands (`search`, `flex`, `multi`, `lookup`, `airlines`, `elal-awards`, `elal-matrix`) take `-o json` or `-o csv`; `show` takes `-o json` or `-o raw`. Status text goes to stderr, so stdout stays a clean parse target. Exit codes: `0` on success, `1` on a failed search or no matches. `itamx --help` lists every command; the README has the full CLI reference.

## Connect an MCP client

### STDIO (local)

```bash
itamx mcp-config
```

prints a configuration such as:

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

### Streamable HTTP

Without a key the server is unauthenticated and serves only on loopback, at `http://127.0.0.1:8000/mcp`:

```bash
itamx-mcp-http
```

For anything beyond loopback, set `MCP_API_KEY` and `MD5_SALT` and use the path-secret URL (see [Authentication](authentication.md)). A typical client configuration, with placeholder values:

```json
{
  "mcpServers": {
    "itamx": {
      "type": "http",
      "url": "https://your-domain.com/app/<MCP_API_KEY>/<HASH>/mcp"
    }
  }
}
```

Use HTTPS for anything beyond localhost: the key and its hash are part of the URL.

## Local development

```bash
conda activate ita-mcp
pip install -e ".[dev]"
```

Run the HTTP server on loopback with a freshly generated key (never reuse a key copied from an example):

```bash
export MCP_API_KEY="$(openssl rand -hex 32)" MD5_SALT="$(openssl rand -hex 16)"
HOST=127.0.0.1 PORT=8000 itamx-mcp-http
printf '%s' "$MD5_SALT$MCP_API_KEY" | shasum -a 256    # the <HASH> path segment
```

## Tests and lint

```bash
pytest -q                 # coverage floor 65%
ruff check . && ruff format --check . && mypy && bandit -q -r src
```

The suite uses recorded fixtures and never contacts Matrix. Single-file runs fail the coverage floor; run the full suite, or add `--no-cov`. To check the live Matrix API by hand:

```bash
ITAMX_LIVE=1 python -m unittest tests.test_live_smoke
```

## Build the docs

```bash
pip install -r requirements-docs.txt
zensical build
```

The site is written to `site/` (git-ignored).
