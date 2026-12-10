# Deployment

## Container image

The `Dockerfile` builds a two-stage `python:3.14-slim` image, like the sibling MCP servers:

- The build stage builds wheels for the project and its dependencies with pip (no dev tools). The project wheel includes `LICENSE`, so the installed `ita_mcp-*.dist-info/licenses/LICENSE` carries the upstream MIT notice.
- The runtime stage installs those wheels, runs as the non-root user `mcp` (uid 1000), and starts `python -m src.server_remote` on port 8000 with `HOST=0.0.0.0`. Binding all interfaces makes `MCP_API_KEY` mandatory: without it the server refuses to start.
- The server writes nothing to disk (no bytecode, no cache files), so the image runs with a read-only root filesystem; give it a `/tmp` tmpfs.
- The healthcheck requests the public `/app/health` endpoint on `PORT`, which carries no secret and does not contact Matrix or the database.

Release builds are published to `ghcr.io/amattas/ita-mcp` for `linux/amd64` and `linux/arm64` by the Release workflow; the Rebuild Docker Image workflow rebuilds an existing tag.

## Run it locally

Export `MCP_API_KEY` and `MD5_SALT` in your shell (for example from a secrets manager), and optionally `DATABASE_URL` or `CACHE_BACKEND=memory`; the commands below pass them through by name, never as values on the command line:

```bash
docker compose up --build
```

`docker-compose.yml` runs the server alone: it publishes `127.0.0.1:8000` only, runs with a read-only root filesystem, a `/tmp` tmpfs, uid 1000, all capabilities dropped and `no-new-privileges`, and has no volume. Compose fails fast if `MCP_API_KEY` or `MD5_SALT` is unset or empty. With neither `DATABASE_URL` nor `CACHE_BACKEND` set, nothing is cached.

Without compose:

```bash
docker build -t ita-mcp:dev .
docker run --rm --read-only --tmpfs /tmp -p 127.0.0.1:8000:8000 -e MCP_API_KEY -e MD5_SALT -e CACHE_BACKEND=memory ita-mcp:dev
```

Pass `-e DATABASE_URL` instead of `CACHE_BACKEND` to cache in PostgreSQL. If the database goes away, the server keeps answering without the cache (see [Configuration](configuration.md#when-the-cache-fails)).

## Behind a gateway

Put a TLS-terminating gateway in front of the container and forward the path unchanged. The endpoint is `https://<host>/app/<MCP_API_KEY>/<HASH>/mcp` (see [Authentication](authentication.md)). On the gateway:

- disable path logging, or the secret ends up in its access log;
- rate-limit `/app/`, in addition to the server's 30-second tarpit;
- expose `/app/health` for liveness checks.

uvicorn's graceful shutdown is 10 s; give an orchestrated deployment a termination grace period of at least 15 s.
