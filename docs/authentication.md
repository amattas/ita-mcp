# Authentication

`python -m src.server_remote` serves MCP over streamable HTTP using the same path-secret scheme as the sibling MCP servers. There is no OAuth. Only `src.server_remote` applies the authentication and bind-address checks; `python -m src.server` is STDIO-only.

## With a key

Set `MCP_API_KEY` and `MD5_SALT` for any non-loopback deployment. The MCP endpoint is then served only at:

```text
https://<host>/app/<MCP_API_KEY>/<HASH>/mcp
```

`<HASH>` is the hex **SHA-256** of `MD5_SALT` followed by `MCP_API_KEY`, or of the key alone when no salt is set. The variable is called `MD5_SALT` for compatibility with the sibling servers; no MD5 is involved. Compute it from the environment, never with the values on a command line:

```bash
printf '%s' "$MD5_SALT$MCP_API_KEY" | shasum -a 256
```

- The URL has no trailing slash; `/mcp/` returns 404.
- A wrong key or hash anywhere under `/app/` gets an empty 404 after a 30-second delay (tarpit, against brute force). The failed attempt is logged with the source IP, never with the path.
- `GET /app/health` is public and returns the status, server name and version. It carries no secret and does not contact Matrix.
- The key may contain only ASCII letters and digits, `-` and `_`, with at least one letter or digit. Any other key stops the server at startup; the message never repeats the key. Generate one with `openssl rand -hex 32`.
- With a key there is no Host/Origin guard, so a reverse proxy can forward the public `Host`.

## Without a key (local only)

The server is unauthenticated at `http://127.0.0.1:8000/mcp` and serves only on loopback: a non-loopback `HOST` without a key refuses to start (exit 1). A Host/Origin guard covers every path, `/app/health` and unknown paths included:

- a `Host` header that is not loopback or the bound address gets 421;
- a foreign or `null` `Origin` gets 403.

This protects the keyless server against DNS rebinding from a browser on the same machine.

## Responses

Every response carries these headers, and no `Server` or `X-Powered-By` header:

| Header | Value |
|---|---|
| `X-Content-Type-Options` | `nosniff` |
| `X-Frame-Options` | `DENY` |
| `X-XSS-Protection` | `1; mode=block` |
| `Referrer-Policy` | `no-referrer` |
| `Cache-Control` | `no-store, no-cache, must-revalidate, private` |
| `Content-Security-Policy` | `default-src 'none'` |

## Logging

The server disables uvicorn's access log. Redaction applies to every log record in the process as it is created (any logger, FastMCP's and uvicorn's included): request targets other than exactly `/app/health` are shown as `[REDACTED]`, an ASGI scope's query string, root path and headers are always hidden, and the exact key and hash are masked anywhere else in a message, its arguments, tracebacks and stack info (case-insensitively, also when percent-encoded). A key shorter than 8 characters is not masked (startup warns about it); its hash always is. `DATABASE_URL` is masked the same way: the whole string, the password as libpq reads it and as URL parsers read it (raw and percent-decoded), and the URL parts a mis-encoded password can end up in (user name, path, query), each only if it is at least 8 characters long; a password under 8 characters logs a warning at startup. At startup the cache logs the database host and name. A URL that libpq and URL parsers read differently (user name, password or hosts), or with an `@` after the one ending the user name and password (an unencoded `@`, `/`, `#` or `?` in the password, or an `@` in a query value), is never passed to libpq, which could read part of the password as the host or another logged value: the server logs one error and disables the cache (see [Configuration](configuration.md#cache-and-the-matrix-web-key)).

## Caveats of the path-secret scheme

The secret is part of the URL, so it appears in client configurations and in any proxy or gateway access log. Terminate TLS at the gateway, disable path logging there, and rate-limit at the gateway. Rotate the key and salt if a URL leaks.
