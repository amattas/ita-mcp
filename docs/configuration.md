# Configuration

Configuration comes from the environment only; the server reads no `.env` file.

## HTTP server (`python -m src.server_remote`)

| Variable | Default | Description |
|---|---|---|
| `MCP_API_KEY` | unset (unauthenticated, loopback `HOST` only) | API key in the endpoint path. ASCII letters, digits, `-` and `_`; under 16 characters logs a warning, and under 8 the key is not masked in logs (the hash still is). Generate with `openssl rand -hex 32` |
| `MD5_SALT` | empty | Salt prepended to the key before SHA-256 hashing. Empty means an unsalted hash and logs a warning. Generate with `openssl rand -hex 16` |
| `HOST` | `127.0.0.1` | Bind address; the container image sets `0.0.0.0`. Surrounding whitespace is trimmed and blank means the default; one pair of brackets around an IPv6 literal is removed (`[::1]` binds `::1`). Without a key only `127.0.0.0/8`, `::1` or `localhost` (any case) is accepted; `[[::1]]`, IPv4-mapped (`::ffff:127.0.0.1`) and zone-scoped (`::1%lo0`) spellings are refused |
| `PORT` | `8000` | Listen port |
| `DEBUG` | `false` | `true` enables debug logging |

Before logging the endpoint the server test-binds every address `HOST` resolves to on `PORT`; if one cannot be bound (address not configured, port in use, name that does not resolve) it exits 1 with `Cannot listen on HOST=... PORT=...: <reason>`. A non-loopback `HOST` without a key also exits 1.

`python -m src.server` (STDIO) reads none of these.

## Redis cache and the Matrix web key

Both transports read these.

| Variable | Default | Description |
|---|---|---|
| `REDIS_URL` | unset | `redis://` or `rediss://` URL, e.g. `redis://:<password>@redis:6379/0`. Unset: no caching. An unparseable URL logs an error (without the URL) and disables the cache. The password and user are redacted from every log record; a password under 8 characters cannot be and logs a warning at startup |
| `CACHE_KEY_PREFIX` | `ita-mcp:` | Prefix of every key, so several services can share one Redis |
| `CACHE_TTL_SEARCH` | `3600` | Seconds an identical Matrix search is answered from Redis; `0` disables response caching. A negative or non-numeric value logs a warning and uses the default |
| `CACHE_TTL_MATRIX_KEY` | `2592000` (30 days) | Seconds the Matrix web key is kept in Redis; `0` keeps it out of Redis (process memory only). Negative or non-numeric values log a warning and use the default |
| `MATRIX_API_KEY` | unset | Matrix's public web API key, if you want to pin it. This key is public (every browser receives it) and is unrelated to `MCP_API_KEY` |

### What is cached

| Data | Key | Value | Expiry |
|---|---|---|---|
| Matrix `/v1/search` response | `<prefix>search:<sha256 of the canonical request body>` | the response JSON | `CACHE_TTL_SEARCH` |
| Matrix web key | `<prefix>matrix-key` | the key as a JSON string | `CACHE_TTL_MATRIX_KEY` |

Matrix error payloads are never stored, and one found in Redis is reported as an error rather than served. Detail (`/v1/summarize`) and location lookups are not cached.

The web key is resolved once per process and then held in memory: `MATRIX_API_KEY`, then Redis, then a fetch from the Matrix web app (stored in Redis when configured), then a built-in fallback. Without `REDIS_URL` the fetched key lives only in process memory. Nothing is written to disk.

### When Redis fails

The cache never fails a tool call. Any Redis error (unreachable, timeout after 2 s, authentication, an unreadable value) is logged as a warning naming the error type, the search goes to Matrix, and the server does not try Redis again for 30 seconds. Connections are opened lazily, so the server starts even when Redis is down.

## Security notes

- **Key in the URL**: the API key and its hash are part of the endpoint path. Use HTTPS only, keep access logs off, and make sure proxies in front do not log paths. The server disables uvicorn's access log and redacts the key and hash from every log record in the process (see [Authentication](authentication.md#logging)).
- **Redis password**: put it in `REDIS_URL` from your secrets manager; the server redacts it from logs. Use `rediss://` when Redis is not on a private network. Cached responses are fare data only, but treat the Redis as internal: do not publish its port.
- **DEBUG logging is not for production**: with `DEBUG=true`, libraries log request and response detail, and anything a client puts into a tool argument can end up in the log.
- **Only `src.server_remote` authenticates.** Serving `src.server:mcp` through any other runner (for example `fastmcp run ... --transport http --host 0.0.0.0`) is unauthenticated.
- **The tools are read-only** and reach only Matrix; still, treat the endpoint URL as a credential, since anyone holding it can spend your Matrix query budget.
