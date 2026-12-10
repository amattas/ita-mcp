# Configuration

Configuration comes from the environment only; the server reads no `.env` file.

## HTTP server (`itamx-mcp-http`)

| Variable | Default | Description |
|---|---|---|
| `MCP_API_KEY` | unset (unauthenticated, loopback `HOST` only) | API key in the endpoint path. ASCII letters, digits, `-` and `_`; under 16 characters logs a warning, and under 8 the key is not masked in logs (the hash still is). Generate with `openssl rand -hex 32` |
| `MD5_SALT` | empty | Salt prepended to the key before SHA-256 hashing. Empty means an unsalted hash and logs a warning. Generate with `openssl rand -hex 16` |
| `HOST` | `127.0.0.1` | Bind address; the container image sets `0.0.0.0`. Surrounding whitespace is trimmed and blank means the default; one pair of brackets around an IPv6 literal is removed (`[::1]` binds `::1`). Without a key only `127.0.0.0/8`, `::1` or `localhost` (any case) is accepted; `[[::1]]`, IPv4-mapped (`::ffff:127.0.0.1`) and zone-scoped (`::1%lo0`) spellings are refused |
| `PORT` | `8000` | Listen port |
| `DEBUG` | `false` | `true` enables debug logging |

Before logging the endpoint the server test-binds every address `HOST` resolves to on `PORT`; if one cannot be bound (address not configured, port in use, name that does not resolve) it exits 1 with `Cannot listen on HOST=... PORT=...: <reason>`. A non-loopback `HOST` without a key also exits 1.

`itamx-mcp` (STDIO) reads none of these.

## Matrix client and caches

| Variable | Default | Description |
|---|---|---|
| `ITAMX_CACHE_DIR` | `~/.cache/itamx` | Response cache (one JSON file per search, 1 h TTL) and the cached Matrix web key (30-day TTL). The container image uses `/data/cache` |
| `ITAMX_NO_CACHE` | unset | Any non-empty value disables the response cache |
| `ITAMX_API_KEY` | unset | Matrix's public web API key, if you want to pin it. Otherwise it is read from the cache, fetched from the Matrix web app, or a built-in fallback is used. This key is public (every browser receives it) and is unrelated to `MCP_API_KEY` |

`itamx cache stats` and `itamx cache clear` manage the response cache from the CLI.

## CLI only

These are read only by CLI commands, never by the MCP server.

| Variable | Used by | Description |
|---|---|---|
| `ITAMX_ELAL_USERNAME`, `ITAMX_ELAL_PASSWORD`, `ITAMX_ELAL_PHONE` | `elal-login`, `elal-browser-login` | Matmid credentials and the phone number for SMS login |
| `ITAMX_ELAL_AUTHORIZATION`, `ITAMX_ELAL_COOKIE` | `elal-awards`, `elal-matrix` | El Al booking headers, instead of a saved session |
| `ITAMX_ELAL_SESSION_FILE`, `ITAMX_ELAL_CREDENTIALS_FILE` | El Al commands | Override `~/.config/itamx/elal-session.json` and `elal-credentials.json` (both written with mode `0600`) |
| `XDG_CONFIG_HOME` | El Al commands | Base of the default `~/.config/itamx/` directory |
| `ITAMX_WRAITH_DIR` | `elal-login --aspx` | Directory of the local login helper project |
| `ITAMX_BIN` | `watch` | The `itamx` executable that `watch` re-runs |
| `TZ` | El Al commands | Time zone sent with El Al searches (default `Asia/Jerusalem`) |

## Security notes

- **Key in the URL**: the API key and its hash are part of the endpoint path. Use HTTPS only, keep access logs off, and make sure proxies in front do not log paths. The server disables uvicorn's access log and redacts the key and hash from every log record in the process (see [Authentication](authentication.md#logging)).
- **DEBUG logging is not for production**: with `DEBUG=true`, libraries log request and response detail, and anything a client puts into a tool argument can end up in the log.
- **Only `itamx-mcp-http` authenticates.** Serving `itamx.mcp.server:mcp` through any other runner (for example `fastmcp run ... --transport http --host 0.0.0.0`) is unauthenticated.
- **The tools are read-only** and reach only Matrix; still, treat the endpoint URL as a credential, since anyone holding it can spend your Matrix query budget.
