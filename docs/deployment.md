# Deployment

## Container image

The `Dockerfile` builds a two-stage `python:3.14-slim` image:

- The build stage installs exactly the dependency set locked in `uv.lock` (`uv sync --locked`, hash-checked, with the `mcp` extra and no dev tools). It fails if `uv.lock` is out of date with `pyproject.toml`; nothing is re-resolved.
- The runtime stage copies that virtualenv, runs as uid/gid 1000 under `tini`, and starts `itamx-mcp-http` on port 8000 with `HOST=0.0.0.0`. Binding all interfaces makes `MCP_API_KEY` mandatory: without it the server refuses to start.
- `/data` (`HOME=/data/home`, `ITAMX_CACHE_DIR=/data/cache`) and `/tmp` are the only writable paths, so the image runs with a read-only root filesystem.
- The healthcheck requests the public `/app/health` endpoint, which carries no secret and does not contact Matrix.

Release builds are published to `ghcr.io/amattas/ita-mcp` for `linux/amd64` and `linux/arm64` by the Release workflow; the Rebuild Docker Image workflow rebuilds an existing tag.

## Run it locally

Export `MCP_API_KEY` and `MD5_SALT` in your shell (for example from a secrets manager); the commands below pass them through by name, never as values on the command line:

```bash
docker build -t itamx-mcp:dev .
docker run --rm -p 127.0.0.1:8000:8000 -e MCP_API_KEY -e MD5_SALT itamx-mcp:dev
# or
docker compose up
```

`docker-compose.yml` requires both variables (it fails fast if either is missing), publishes `127.0.0.1:8000` only, and runs with a read-only root filesystem, `/tmp` as tmpfs, uid 1000, all capabilities dropped, `no-new-privileges`, and a named volume at `/data`.

## Behind a gateway

Put a TLS-terminating gateway in front of the container and forward the path unchanged. The endpoint is `https://<host>/app/<MCP_API_KEY>/<HASH>/mcp` (see [Authentication](authentication.md)). On the gateway:

- disable path logging, or the secret ends up in its access log;
- rate-limit `/app/`, in addition to the server's 30-second tarpit;
- expose `/app/health` for liveness checks.

uvicorn's graceful shutdown is 10 s; give an orchestrated deployment a termination grace period of at least 15 s.
