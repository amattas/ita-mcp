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

## Cache and the Matrix web key

Both transports read these. The cache is optional: `CACHE_BACKEND=memory` selects a
process-local cache; otherwise a set `DATABASE_URL` selects PostgreSQL; with neither,
every search goes to Matrix.

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | unset | PostgreSQL URL (or libpq `key=value` string) of the cache database, e.g. `postgresql://ita_mcp:<password>@<host>:5432/ita_mcp?sslmode=require`. Percent-encode special characters in the user name, password and query values (`@` as `%40`, `/` as `%2F`, `#` as `%23`, `?` as `%3F`, `%` as `%25`, `[`/`]` as `%5B`/`%5D`); a hex password (`openssl rand -hex 24`) needs none. The server uses a URL only if libpq and Python's URL parser read the same user name, password and host(s) from it, after percent-decoding and with `user`, `password` and `host` query parameters applied (they override the userinfo and host, the last one wins), and no `@` follows the one that ends the user name and password, so an unencoded `@` in a query value is rejected too. Otherwise libpq could read part of the password as the host or another logged value: the server logs one error (without the URL) and disables the cache without connecting. A string libpq cannot parse, including a `%` escape that does not decode to UTF-8, is rejected the same way. `key=value` strings are not compared; quote a value with spaces there. The password is redacted from every log record (see [Logging](authentication.md#logging)); a password under 8 characters cannot be and logs a warning at startup |
| `CACHE_BACKEND` | unset | `memory` for a process-local cache (local development); takes precedence over `DATABASE_URL` |
| `CACHE_TTL_SEARCH` | `3600` | Seconds an identical Matrix search is answered from the cache; `0` disables response caching. A negative or non-numeric value logs a warning and uses the default. Read once at startup |
| `CACHE_TTL_MATRIX_KEY` | `2592000` (30 days) | Seconds the Matrix web key is kept in the cache; `0` keeps it out of the cache (process memory only). Negative or non-numeric values log a warning and use the default. Read once at startup |
| `MATRIX_API_KEY` | unset | Matrix's public web API key, if you want to pin it. This key is public (every browser receives it) and is unrelated to `MCP_API_KEY` |

### What is cached

| Data | Key | Value | Expiry |
|---|---|---|---|
| Matrix `/v1/search` response | `search:<sha256 of the canonical request body>` | the response JSON | `CACHE_TTL_SEARCH` |
| Matrix web key | `matrix-key` | the key as a JSON string | `CACHE_TTL_MATRIX_KEY` |

Matrix error payloads are never stored, and one found in the cache is reported as an error rather than served. Detail (`/v1/summarize`) and location lookups are not cached.

The web key is resolved once per process and then held in memory: `MATRIX_API_KEY`, then the cache, then a fetch from the Matrix web app (stored in the cache when one is configured), then a built-in fallback. Without a cache the fetched key lives only in process memory. Nothing is written to disk.

### The PostgreSQL backend

- connects lazily on first use (startup never waits for the database), through a pool of 1 to 3 connections with a 2 s checkout timeout and 3 s connect and statement timeouts, as `application_name=ita-mcp`;
- creates its table, `cache_entries` (`key text primary key, value text, expires_at timestamptz`, an `UNLOGGED` table: a database crash may empty it), and the index `cache_entries_expires_idx` on first connect. The database user needs `CREATE` on schema `public`; if it lacks it, the server logs a warning naming the fix (`GRANT ALL ON SCHEMA public TO <user>`, run as `postgres`). No extension is needed;
- expires entries lazily on read and sweeps up to 500 expired rows on every 50th write; there is no scheduled job;
- uses TLS as the URL says (`sslmode=require` encrypts without verifying the server certificate; `sslmode=verify-full` with `sslrootcert` verifies it).

### When the cache fails

The cache never fails a tool call. Any database error (unreachable, timeout, authentication, missing privilege) is logged (at most once a minute per operation, naming the error type), the search goes to Matrix, and the server does not try the database again for 30 seconds. A cached value that is not valid JSON is logged the same way and treated as a miss (the fresh result overwrites it), without the 30-second pause.

## Security notes

- **Key in the URL**: the API key and its hash are part of the endpoint path. Use HTTPS only, keep access logs off, and make sure proxies in front do not log paths. The server disables uvicorn's access log and redacts the key and hash from every log record in the process (see [Authentication](authentication.md#logging)).
- **Database password**: put it in `DATABASE_URL` from your secrets manager; the server redacts it from logs if it is at least 8 characters long. Use a long random password (`openssl rand -hex 24` needs no percent-encoding) and a private address with `sslmode=require` (or `verify-full`). Cached responses are fare data only, but give the service its own database and user.
- **DEBUG logging is not for production**: with `DEBUG=true`, libraries log request and response detail, and anything a client puts into a tool argument can end up in the log.
- **Only `src.server_remote` authenticates.** Serving `src.server:mcp` through any other runner (for example `fastmcp run ... --transport http --host 0.0.0.0`) is unauthenticated.
- **The tools are read-only** and reach only Matrix; still, treat the endpoint URL as a credential, since anyone holding it can spend your Matrix query budget.
