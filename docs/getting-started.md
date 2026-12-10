# Getting Started

This guide installs the server, connects an MCP client and runs the checks.

## Install

Requirements: Python 3.14. The project's own environments use conda (Miniforge).

```bash
conda create -n ita-mcp -c conda-forge python=3.14
conda activate ita-mcp
pip install -e .               # the server
pip install -e ".[dev]"        # plus the test and lint toolchain
```

## Connect an MCP client

### STDIO (local)

`python -m src.server` speaks MCP over stdio and opens no network port. A Claude Desktop style configuration:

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

Add `"env": {"CACHE_BACKEND": "memory"}` to cache Matrix responses in the process, or `DATABASE_URL` for PostgreSQL (see [Configuration](configuration.md)).

### Streamable HTTP

Without a key the server is unauthenticated and serves only on loopback, at `http://127.0.0.1:8000/mcp`:

```bash
python -m src.server_remote
```

For anything beyond loopback, set `MCP_API_KEY` and `MD5_SALT` and use the path-secret URL (see [Authentication](authentication.md)). A typical client configuration, with placeholder values:

```json
{
  "mcpServers": {
    "ita-matrix": {
      "type": "http",
      "url": "https://your-domain.com/app/<MCP_API_KEY>/<HASH>/mcp"
    }
  }
}
```

Use HTTPS for anything beyond localhost: the key and its hash are part of the URL.

## Local development

Run the HTTP server on loopback with a freshly generated key (never reuse a key copied from an example):

```bash
export MCP_API_KEY="$(openssl rand -hex 32)" MD5_SALT="$(openssl rand -hex 16)"
HOST=127.0.0.1 PORT=8000 python -m src.server_remote
printf '%s' "$MD5_SALT$MCP_API_KEY" | shasum -a 256    # the <HASH> path segment
```

## Tests and lint

```bash
pytest -q                 # coverage floor from pyproject.toml
ruff check . && ruff format --check . && mypy && bandit -q -r src
```

The suite uses recorded fixtures and the memory cache backend; it never contacts Matrix or a real database. Single-file runs fail the coverage floor; run the full suite, or add `--no-cov`.

The PostgreSQL cache tests run only when `TEST_DATABASE_URL` points at a scratch database (the tests delete every cache entry in it):

```bash
export PGTEST_PASSWORD="$(openssl rand -hex 24)"
docker run -d --rm --name pgtest -e POSTGRES_PASSWORD="$PGTEST_PASSWORD" -p 127.0.0.1:55432:5432 postgres:18
TEST_DATABASE_URL="postgresql://postgres:$PGTEST_PASSWORD@127.0.0.1:55432/postgres" pytest -q
docker stop pgtest
```

To check the live Matrix API by hand:

```bash
MATRIX_LIVE=1 python -m unittest tests.test_live_smoke
```

## Build the docs

```bash
pip install -r requirements-docs.txt
zensical build
```

The site is written to `site/` (git-ignored).
