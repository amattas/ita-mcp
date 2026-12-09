"""Streamable-HTTP transport for the itamx MCP server, with path-secret authentication.

Ported from the sibling obsidian-mcp server (``src/server_remote.py``). With
``MCP_API_KEY`` set, MCP is served only at
``/app/{MCP_API_KEY}/{sha256(MD5_SALT + MCP_API_KEY)}/mcp``; ``/app/health`` is
public. Without a key the server is unauthenticated at ``/mcp`` and refuses to
start unless it binds a loopback address.

Designed to run behind a TLS-terminating gateway when exposed beyond loopback.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import os
import re
import urllib.parse
from collections.abc import Mapping
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import Response
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from itamx import __version__
from itamx.mcp.server import mcp

logger = logging.getLogger(__name__)

HEALTH_PATH = "/app/health"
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
        logger.warning(
            "MCP_API_KEY is too short. Use at least 32 random characters "
            "(for example: openssl rand -hex 32)."
        )


def is_loopback_host(host: str) -> bool:
    """True for ``localhost`` and loopback IP literals (127.0.0.0/8, ::1)."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


_REDACTED = "[REDACTED]"
# The only request target uvicorn's loggers may print, compared byte for byte with
# the raw target (no query, no suffix, no encoding).
_PUBLIC_TARGETS = frozenset({HEALTH_PATH})
# uvicorn's (0.56) request-line formats -> index of the request-target argument:
# the access line (h11/httptools/zttp) and the websocket lines on uvicorn.error.
_REQUEST_LINE_TARGET = {
    '%s - "%s %s HTTP/%s" %d': 2,
    '%s - "WebSocket %s" [accepted]': 1,
    '%s - "WebSocket %s" 403': 1,
    '%s - "WebSocket %s" %d': 1,
}
# Scope keys (the scope uvicorn.asgi logs at trace level): the path keys follow the
# allowlist; the others are always replaced, whatever they hold.
_SCOPE_PATH_KEYS = frozenset({"path", "raw_path"})
_SCOPE_HIDDEN_KEYS = frozenset({"query_string", "root_path", "headers"})
_MAX_DECODES = 3


def _public_or_redacted(value: object) -> object:
    """value if it is an allowlisted target, else the redaction marker (same type)."""
    if isinstance(value, bytes):
        return value if value.decode("latin-1") in _PUBLIC_TARGETS else b"[REDACTED]"
    return value if value in _PUBLIC_TARGETS else _REDACTED


def _hidden(value: object) -> object:
    return b"[REDACTED]" if isinstance(value, bytes) else _REDACTED


class _SecretRedactingFilter(logging.Filter):
    """Keeps request targets and the path secrets out of the logs.

    Allowlist, not pattern matching: the request target in uvicorn's request lines
    (access log; websocket lines on uvicorn.error) and the ``path``/``raw_path`` of a
    logged scope (uvicorn.asgi at trace level) are printed only if the raw target
    is exactly ``/app/health``; anything else, in any encoding, case or shape,
    becomes ``[REDACTED]``. The scope's query string, root path and headers are
    always replaced. Arguments keep their position and type, so uvicorn's
    AccessFormatter can still unpack client/method/path/version/status.

    Free text (other messages, exception text) has no structure to allowlist: there
    the exact key and hash are masked, case-insensitively and after up to three
    percent-decodes. If one survives in the formatted message (split across
    arguments, or produced by a ``%r`` repr) the record is flattened to its masked
    message.
    """

    def __init__(self) -> None:
        super().__init__()
        self._secrets: set[str] = set()
        self._pattern = re.compile(r"(?!)")  # matches nothing until add()

    def add(self, *values: str) -> None:
        self._secrets.update(value for value in values if value)
        alternatives = sorted(self._secrets, key=len, reverse=True)
        self._pattern = re.compile(
            "|".join(re.escape(value) for value in alternatives), re.IGNORECASE
        )

    def _leaks(self, text: str) -> bool:
        for _ in range(_MAX_DECODES + 1):
            if self._pattern.search(text):
                return True
            decoded = urllib.parse.unquote(text)
            if decoded == text:
                return False
            text = decoded
        return False

    def _mask(self, text: str) -> str:
        masked = self._pattern.sub(_REDACTED, text)
        for _ in range(_MAX_DECODES):  # only an encoded secret is left: decode it
            if not self._leaks(masked):
                break
            masked = self._pattern.sub(_REDACTED, urllib.parse.unquote(masked))
        return masked

    def _redact_mapping(self, mapping: Mapping[Any, object]) -> dict[Any, object]:
        """A scope or ASGI message: allowlist the path, hide query/root/headers."""
        redacted: dict[Any, object] = {}
        for key, item in mapping.items():
            if key in _SCOPE_PATH_KEYS:
                redacted[key] = _public_or_redacted(item)
            elif key in _SCOPE_HIDDEN_KEYS:
                redacted[key] = _hidden(item)
            else:
                redacted[key] = self._redact_arg(item)
        return redacted

    def _redact_arg(self, value: object) -> object:
        if isinstance(value, str):
            return self._mask(value)
        if isinstance(value, bytes):
            text = value.decode("latin-1")
            masked = self._mask(text)
            return value if masked == text else masked.encode("utf-8", "replace")
        # Numbers stay numbers so %d/%f keep working; filter()'s final check applies.
        if value is None or isinstance(value, (int, float)):
            return value
        if isinstance(value, Mapping):
            return self._redact_mapping(value)
        try:
            text = str(value)
        except Exception:  # an unprintable arg: the final check below decides
            return value
        masked = self._mask(text)
        return value if masked == text else masked

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secrets:
            return True
        msg, args = record.msg, record.args
        if isinstance(args, tuple):
            redacted = [self._redact_arg(arg) for arg in args]
            target = _REQUEST_LINE_TARGET.get(msg) if isinstance(msg, str) else None
            if target is not None and target < len(args):
                redacted[target] = _public_or_redacted(args[target])
            record.args = tuple(redacted)
        elif isinstance(args, Mapping):
            record.args = self._redact_mapping(args)
        if isinstance(msg, str):
            # The format string is never percent-decoded: "%de" is a placeholder.
            record.msg = self._pattern.sub(_REDACTED, msg)
        try:
            message: str | None = record.getMessage()
        except Exception:  # a redacted arg no longer fits its placeholder
            message = None
        if message is None or self._leaks(message):
            record.msg = self._mask(str(record.msg) if message is None else message)
            record.args = ()
        if record.exc_info:
            text = record.exc_text or logging.Formatter().formatException(
                record.exc_info
            )
            masked = self._mask(text)
            if masked != text:
                record.exc_text, record.exc_info = masked, None
        return True


_redacting_filter = _SecretRedactingFilter()


class _RedactingRecordFactory:
    """LogRecord factory that redacts every record as it is created.

    Logger and handler filters cannot cover every path: a logger's filters skip
    records propagated from its children, some loggers do not propagate to the root
    (fastmcp's, uvicorn's) and bring their own handlers, and handlers can be replaced
    after startup (fastmcp's configure_logging, uvicorn's dictConfig). Every record a
    ``Logger`` creates passes through the record factory, so redacting here covers
    all loggers and handlers, present and future, in this process. ``extra`` fields
    are set after the factory runs; no handler configured here formats them.
    """

    def __init__(self, base: Any) -> None:
        self._base = base

    def __call__(self, *args: Any, **kwargs: Any) -> logging.LogRecord:
        record = self._base(*args, **kwargs)
        try:
            # Looked up per call, so tests can swap in a fresh filter.
            _redacting_filter.filter(record)
        except Exception:  # fail closed: never emit a record that was not redacted
            record.msg, record.args = "[log record dropped: redaction failed]", ()
            record.exc_info = record.exc_text = record.stack_info = None
        return record


def _install_log_redaction(*secrets: str) -> None:
    _redacting_filter.add(*secrets)
    if not isinstance(logging.getLogRecordFactory(), _RedactingRecordFactory):
        logging.setLogRecordFactory(
            _RedactingRecordFactory(logging.getLogRecordFactory())
        )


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
        _install_log_redaction(api_key, api_key_hash)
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

    # Without a key, FastMCP's Host/Origin guard ("auto": enforced when the socket is
    # loopback) blocks DNS-rebinding requests from browsers. With a key the path
    # secret already does, and the guard would reject a local reverse proxy that
    # forwards the public Host header.
    mcp_app = mcp.http_app(
        stateless_http=True,
        host_origin_protection=False if api_key else "auto",
    )
    # A trailing-slash redirect would echo the key and hash in a Location header.
    mcp_app.router.redirect_slashes = False

    app = FastAPI(
        title="itamx MCP Remote Server",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,  # see above: no Location header with the secrets
        lifespan=mcp_app.lifespan,  # REQUIRED: runs the MCP session manager
    )
    app.add_middleware(SecurityHeadersMiddleware)

    # Public and unauthenticated: no secret, path, pid or error text.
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


def run() -> None:
    """Serve MCP over streamable HTTP, configured from the environment."""
    _configure_logging()
    host = os.getenv("HOST") or DEFAULT_HOST
    port = _port_from_env()
    api_key = os.getenv("MCP_API_KEY") or None
    app = create_app(api_key, os.getenv("MD5_SALT", ""), host=host)

    display_host = f"[{host}]" if ":" in host else host
    base = f"http://{display_host}:{port}"
    if api_key:
        logger.info("MCP endpoint: %s/app/%s/%s/mcp", base, _REDACTED, _REDACTED)
        logger.warning(
            "Keep the API key secret and terminate TLS in front of this server"
        )
    else:
        logger.info("MCP endpoint (UNAUTHENTICATED): %s/mcp", base)
    logger.info("Health check (public): %s%s", base, HEALTH_PATH)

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
