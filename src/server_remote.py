#!/usr/bin/env python3
"""ITA Matrix MCP remote server: streamable HTTP with path-secret authentication.

Run with ``python -m src.server_remote``. With ``MCP_API_KEY`` set, MCP is served
only at ``/app/{MCP_API_KEY}/{sha256(MD5_SALT + MCP_API_KEY)}/mcp``; ``/app/health``
is public. Without a key the server is unauthenticated at ``/mcp``, refuses to start
unless it binds a loopback address, and answers a non-loopback Host (421) or a
foreign Origin (403) on every path, health included.

Designed to run behind a TLS-terminating gateway when exposed beyond loopback.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import os
import re
import socket

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastmcp.server.http import HostOriginGuardMiddleware
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ._version import __version__
from .log_redaction import HEALTH_PATH, MIN_REDACTED_LENGTH, REDACTED, register_secrets
from .server import mcp
from .services.cache import get_cache

logger = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
# Delay before answering a 404 under /app/ (anti-brute-force).
TARPIT_SECONDS: float = 30.0
# Indirection so tests can observe the tarpit without waiting for it.
_sleep = asyncio.sleep

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "X-XSS-Protection": "1; mode=block",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store, no-cache, must-revalidate, private",
    "Content-Security-Policy": "default-src 'none'",
}
_STRIPPED_HEADERS = ("server", "x-powered-by")

# ASCII letters and digits, '-' and '_', with at least one letter or digit.
_API_KEY_PATTERN = re.compile(r"[A-Za-z0-9_-]*[A-Za-z0-9][A-Za-z0-9_-]*")
_MIN_KEY_LENGTH = 16


def compute_api_key_hash(api_key: str, md5_salt: str = "") -> str:
    """Hex SHA-256 of ``MD5_SALT + key`` (of the key alone without a salt).

    The variable is called MD5_SALT for compatibility with the sibling servers;
    no MD5 is involved.
    """
    return hashlib.sha256(f"{md5_salt}{api_key}".encode()).hexdigest()


def validate_api_key(api_key: str) -> None:
    """Exit unless the key is ASCII ``[A-Za-z0-9_-]`` only; warn on short keys.

    The message never echoes the key.
    """
    if not _API_KEY_PATTERN.fullmatch(api_key):
        raise SystemExit(
            "MCP_API_KEY contains invalid characters. Use only ASCII letters, digits, "
            "'-' and '_' (for example: openssl rand -hex 32)."
        )
    if len(api_key) < _MIN_KEY_LENGTH:
        unmasked = len(api_key) < MIN_REDACTED_LENGTH
        logger.warning(
            "MCP_API_KEY is too short. Use at least 32 random characters "
            "(for example: openssl rand -hex 32).%s",
            (
                f" Log redaction is disabled for a key under {MIN_REDACTED_LENGTH} "
                "characters (the path hash is still redacted)."
                if unmasked
                else ""
            ),
        )


def normalize_host(host: str) -> str:
    """The bind address for ``HOST``: surrounding whitespace is trimmed, one pair of
    brackets around an IPv6 literal is removed (``[::1]`` -> ``::1``) and
    ``localhost`` is lowercased; anything else is kept. Idempotent."""
    host = host.strip()
    if host.startswith("[") and host.endswith("]"):
        inner = host[1:-1]
        try:
            return inner if ipaddress.ip_address(inner).version == 6 else host
        except ValueError:
            return host
    return "localhost" if host.lower() == "localhost" else host


def is_loopback_host(host: str) -> bool:
    """True if ``normalize_host(host)`` is ``localhost`` or a bindable loopback literal.

    Accepts 127.0.0.0/8 and ``::1``. Refuses IPv4-mapped (``::ffff:127.0.0.1``; an
    IPv6-only socket cannot bind it) and zone-scoped (``::1%lo0``; the zone must name
    a real interface on Linux) spellings, so a host that passes this check does not
    then fail to bind in uvicorn.
    """
    host = normalize_host(host)
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and (
        address.scope_id is not None or address.ipv4_mapped is not None
    ):
        return False
    return address.is_loopback


class SecurityHeadersMiddleware:
    """Sets the security headers on every response start (streaming included)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers[name] = value
                for name in _STRIPPED_HEADERS:
                    if name in headers:
                        del headers[name]
            await send(message)

        await self.app(scope, receive, send_with_headers)


def create_app(
    api_key: str | None, md5_salt: str = "", *, host: str = DEFAULT_HOST
) -> FastAPI:
    """Build the ASGI app.

    With a key, MCP is served only under ``/app/{key}/{hash}/mcp``. Without one it is
    served unauthenticated at ``/mcp``, and only if ``host`` is a loopback address;
    otherwise this raises SystemExit with a message for stderr.
    """
    if api_key:
        validate_api_key(api_key)
        if md5_salt:
            logger.info("MCP_API_KEY is set - path authentication with salted hash")
        else:
            logger.warning(
                "MCP_API_KEY is set but MD5_SALT is not - using an unsalted hash"
            )
        api_key_hash = compute_api_key_hash(api_key, md5_salt)
        # Encoded spellings need no entry: the filter also checks decoded text.
        register_secrets(api_key, api_key_hash)
        mount_path = f"/app/{api_key}/{api_key_hash}"
    else:
        if not is_loopback_host(host):
            raise SystemExit(
                f"Refusing to start: MCP_API_KEY is not set and HOST={host!r} is not a "
                "loopback address. Set MCP_API_KEY (and MD5_SALT) to serve on this "
                "address, or bind HOST to 127.0.0.1, ::1 or localhost."
            )
        logger.warning(
            "MCP_API_KEY not set - serving UNAUTHENTICATED on loopback address %s", host
        )
        mount_path = ""

    # FastMCP's own Host/Origin guard stays off: without a key the guard wraps the
    # whole app instead (below), so it covers health and the 404 handler too.
    mcp_app = mcp.http_app(stateless_http=True, host_origin_protection=False)
    # A trailing-slash redirect would echo the key and hash in a Location header.
    mcp_app.router.redirect_slashes = False

    app = FastAPI(
        title="ITA Matrix MCP Remote Server",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,  # see above: no Location header with the secrets
        lifespan=mcp_app.lifespan,  # REQUIRED: runs the MCP session manager
    )
    if not api_key:
        # DNS-rebinding guard for the keyless (loopback-only) server: a Host that is
        # not loopback or the bound address gets 421, a foreign or "null" Origin 403,
        # on every path. "strict" because a keyless server always binds loopback.
        # With a key the path secret covers this, and the guard would reject a local
        # reverse proxy that forwards the public Host header.
        app.add_middleware(HostOriginGuardMiddleware, mode="strict")
    # Added last, so outermost: the guard's 421/403 carry the headers too.
    app.add_middleware(SecurityHeadersMiddleware)

    # Public and unauthenticated (keyless: behind the Host/Origin guard like the rest
    # of the app): no secret, path, pid or error text.
    @app.get(HEALTH_PATH)
    async def health_check() -> dict[str, str]:
        return {"status": "healthy", "server": mcp.name, "version": __version__}

    app.mount(mount_path or "/", mcp_app)

    async def not_found_handler(request: Request, exc: Exception) -> Response:
        path = request.url.path
        if mount_path and path.startswith("/app/") and path != HEALTH_PATH:
            # The path is never logged: a near-miss can carry the real key or hash.
            logger.warning(
                "Invalid authentication path attempted from %s",
                request.client.host if request.client else "unknown",
            )
            await _sleep(TARPIT_SECONDS)
        # Empty body, so an upstream proxy can render its own 404 page.
        return Response(status_code=404)

    async def server_error_handler(request: Request, exc: Exception) -> Response:
        # Runs outside the middleware stack, so it sets the headers itself; no detail.
        return Response(status_code=500, headers=SECURITY_HEADERS)

    app.add_exception_handler(404, not_found_handler)
    app.add_exception_handler(Exception, server_error_handler)
    return app


def _configure_logging() -> None:
    debug = os.getenv("DEBUG", "false").lower() == "true"
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # Redaction is not configured here: create_app() installs a record factory that
    # covers every logger and handler.


def _port_from_env() -> int:
    raw = os.getenv("PORT") or str(DEFAULT_PORT)
    try:
        port = int(raw)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise SystemExit(f"PORT must be an integer from 1 to 65535, got {raw!r}.")
    return port


def _check_bindable(host: str, port: int) -> None:
    """Exit 1 unless every address ``host`` resolves to can be bound on ``port``.

    uvicorn binds the same getaddrinfo results the same way (asyncio/uvloop:
    SO_REUSEADDR on POSIX, IPv6-only for AF_INET6) and would fail later with a
    traceback or another exit status; checking first keeps every refusal to start at
    exit 1 with one message, for example for a 127.x address no interface carries
    (macOS), a port in use, a name that does not resolve, or a DNS label over 63
    characters (a UnicodeError from the IDNA codec). Each test socket is closed
    before this returns or exits.
    """
    try:
        infos = socket.getaddrinfo(
            host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE
        )
        for family, kind, proto, _, address in infos:
            with socket.socket(family, kind, proto) as sock:
                if os.name == "posix":
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if family == socket.AF_INET6 and hasattr(socket, "IPV6_V6ONLY"):
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                sock.bind(address)
    except (OSError, ValueError) as exc:  # UnicodeError is a ValueError
        reason = (exc.strerror if isinstance(exc, OSError) else None) or str(exc)
        raise SystemExit(
            f"Cannot listen on HOST={host!r} PORT={port}: "
            f"{reason or exc.__class__.__name__}."
        ) from None


def run() -> None:
    """Serve MCP over streamable HTTP, configured from the environment."""
    _configure_logging()
    # Normalised exactly once: the loopback check, the pre-bind check, the logged
    # URLs and uvicorn all use this value. Blank (or whitespace) means the default.
    host = normalize_host(os.getenv("HOST") or "") or DEFAULT_HOST
    port = _port_from_env()
    api_key = os.getenv("MCP_API_KEY") or None
    app = create_app(api_key, os.getenv("MD5_SALT", ""), host=host)
    _check_bindable(host, port)

    display_host = f"[{host}]" if ":" in host else host
    base = f"http://{display_host}:{port}"
    if api_key:
        logger.info("MCP endpoint: %s/app/%s/%s/mcp", base, REDACTED, REDACTED)
        logger.warning(
            "Keep the API key secret and terminate TLS in front of this server"
        )
    else:
        logger.info("MCP endpoint (UNAUTHENTICATED): %s/mcp", base)
    logger.info("Health check (public): %s%s", base, HEALTH_PATH)
    # Reads DATABASE_URL now, so its password is registered for redaction and the
    # cache state is logged at startup; it does not connect (the first search does).
    get_cache()

    uvicorn.run(
        app,
        host=host,
        port=port,
        loop="auto",  # uvloop when installed
        http="auto",  # httptools when installed
        log_level="warning",
        access_log=False,  # request targets carry the key
        server_header=False,
        date_header=False,
        # Tarpitted requests would otherwise hold shutdown for TARPIT_SECONDS.
        timeout_graceful_shutdown=10,
    )


if __name__ == "__main__":
    run()
