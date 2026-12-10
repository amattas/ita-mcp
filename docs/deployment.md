# Deployment

## Container image

The `Dockerfile` builds a two-stage `python:3.14-slim` image, like the sibling MCP servers:

- The build stage builds wheels for the project and its dependencies with pip (no dev tools). The project wheel includes `LICENSE`, so the installed `ita_mcp-*.dist-info/licenses/LICENSE` carries the upstream MIT notice.
- The runtime stage installs those wheels, runs as the non-root user `mcp` (uid 1000), and starts `python -m src.server_remote` on port 8000 with `HOST=0.0.0.0`. Binding all interfaces makes `MCP_API_KEY` mandatory: without it the server refuses to start.
- The server writes nothing to disk (no bytecode, no cache files), so the image runs with a read-only root filesystem; give it a `/tmp` tmpfs.
- The healthcheck requests the public `/app/health` endpoint on `PORT`, which carries no secret and does not contact Matrix or Redis.

Release builds are published to `ghcr.io/amattas/ita-mcp` for `linux/amd64` and `linux/arm64` by the Release workflow; the Rebuild Docker Image workflow rebuilds an existing tag.

## Run it locally

Export `MCP_API_KEY`, `MD5_SALT` and `REDIS_PASSWORD` in your shell (for example from a secrets manager); the commands below pass them through by name, never as values on the command line:

```bash
docker compose up --build
```

`docker-compose.yml` runs two services:

| Service | Image | Notes |
|---|---|---|
| `ita-mcp` | built from the `Dockerfile` | publishes `127.0.0.1:8000` only; `REDIS_URL` points at the `redis` service |
| `redis` | `redis:8.2.3-alpine` (pinned) | no published port; no RDB or AOF persistence; `maxmemory 128mb` with `allkeys-lru`; password from `REDIS_PASSWORD` |

Both run with a read-only root filesystem, tmpfs for writable paths, a non-root user, all capabilities dropped and `no-new-privileges`, and neither has a volume. Compose fails fast if `MCP_API_KEY`, `MD5_SALT` or `REDIS_PASSWORD` is unset or empty.

To run without a cache, start only the server image:

```bash
docker build -t ita-mcp:dev .
docker run --rm --read-only --tmpfs /tmp -p 127.0.0.1:8000:8000 -e MCP_API_KEY -e MD5_SALT ita-mcp:dev
```

Add `-e REDIS_URL` to use an existing Redis. If Redis goes away, the server keeps answering without the cache (see [Configuration](configuration.md#when-redis-fails)).

## Behind a gateway

Put a TLS-terminating gateway in front of the container and forward the path unchanged. The endpoint is `https://<host>/app/<MCP_API_KEY>/<HASH>/mcp` (see [Authentication](authentication.md)). On the gateway:

- disable path logging, or the secret ends up in its access log;
- rate-limit `/app/`, in addition to the server's 30-second tarpit;
- expose `/app/health` for liveness checks.

uvicorn's graceful shutdown is 10 s; give an orchestrated deployment a termination grace period of at least 15 s.
