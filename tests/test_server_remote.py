"""Tests for src.server_remote and src.log_redaction.

Path-secret auth, bind policy, Host/Origin guard, headers, tarpit and log redaction.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import secrets
import socket
import subprocess
import sys
import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient
from uvicorn.logging import (
    TRACE_LOG_LEVEL,
    AccessFormatter,
    DefaultFormatter,
)
from uvicorn.middleware.message_logger import MessageLoggerMiddleware
from uvicorn.protocols.utils import (
    get_client_addr,
    get_path_with_query_string,
)

from src import log_redaction, server_remote
from src._version import __version__

REPO_ROOT = Path(__file__).resolve().parent.parent

# Throwaway secrets, generated per run; the hash is computed here independently.
KEY = "k" + secrets.token_hex(16) + "-_" + secrets.token_hex(4)
SALT = secrets.token_hex(12)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


HASH = sha256_hex(SALT + KEY)
MCP_PATH = f"/app/{KEY}/{HASH}/mcp"
SERVER_NAME = "ITA Matrix MCP Server"

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}

EXPECTED_SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "x-xss-protection": "1; mode=block",
    "referrer-policy": "no-referrer",
    "cache-control": "no-store, no-cache, must-revalidate, private",
    "content-security-policy": "default-src 'none'",
}


@pytest.fixture(autouse=True)
def tarpit_calls(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Replace the tarpit sleep with a recorder: no delay, but every call is seen."""
    calls: list[float] = []

    async def record(seconds: float) -> None:
        calls.append(seconds)

    monkeypatch.setattr(server_remote, "_sleep", record)
    return calls


@pytest.fixture(autouse=True)
def fresh_log_redaction(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Each test starts with a filter that knows no secret, installed nowhere.

    The filter and the record factory are process-global; without this a secret
    registered by an earlier test would keep redacting and hide a missing
    installation in a later one.
    """
    monkeypatch.setattr(
        log_redaction, "_redacting_filter", log_redaction._SecretRedactingFilter()
    )
    factory = logging.getLogRecordFactory()
    assert not isinstance(factory, log_redaction._RedactingRecordFactory)
    yield
    logging.setLogRecordFactory(factory)


@contextmanager
def running(
    api_key: str | None = KEY,
    salt: str = SALT,
    host: str = "127.0.0.1",
    base_url: str = "http://testserver",
) -> Iterator[TestClient]:
    app = server_remote.create_app(api_key, salt, host=host)
    with TestClient(app, base_url=base_url, raise_server_exceptions=False) as client:
        yield client


def assert_no_secrets(response: Any) -> None:
    exposed = response.text + repr(response.headers.multi_items())
    assert KEY not in exposed
    assert HASH not in exposed
    assert HASH[:8] not in exposed
    assert "location" not in response.headers


def assert_security_headers(response: Any) -> None:
    for name, value in EXPECTED_SECURITY_HEADERS.items():
        assert response.headers.get(name) == value, name
    assert "server" not in response.headers
    assert "x-powered-by" not in response.headers


@pytest.mark.parametrize(
    ("server_salt", "client_salt", "status"),
    [
        ("", "", 200),
        (SALT, SALT, 200),
        ("s@lt with spaces/and:colons", "s@lt with spaces/and:colons", 200),
        (SALT, "", 404),
        ("", SALT, 404),
        (SALT, SALT + "x", 404),
    ],
    ids=[
        "unsalted",
        "salted",
        "odd-salt",
        "salt-dropped",
        "salt-added",
        "salt-changed",
    ],
)
def test_salt_is_part_of_the_path_secret(
    tarpit_calls: list[float], server_salt: str, client_salt: str, status: int
) -> None:
    path = f"/app/{KEY}/{sha256_hex(client_salt + KEY)}/mcp"
    with running(salt=server_salt) as client:
        response = client.post(path, json=INITIALIZE, headers=MCP_HEADERS)
    assert response.status_code == status
    assert (SERVER_NAME in response.text) is (status == 200)
    assert tarpit_calls == ([] if status == 200 else [30.0])
    assert server_remote.compute_api_key_hash(KEY, server_salt) == sha256_hex(
        server_salt + KEY
    )


@pytest.mark.parametrize(
    ("method", "path", "status", "tarpitted"),
    [
        ("POST", MCP_PATH, 200, False),
        ("POST", f"/app/wrong-key-0123456789/{HASH}/mcp", 404, True),
        ("POST", f"/app/{KEY}/{'0' * 64}/mcp", 404, True),
        ("POST", f"/app/{KEY}/{HASH[:-1]}/mcp", 404, True),
        ("POST", f"/app/{KEY}/{HASH.upper()}/mcp", 404, True),
        ("POST", f"/app/{HASH}/{KEY}/mcp", 404, True),
        ("POST", f"/app/{KEY}/mcp", 404, True),
        ("POST", f"/app/{KEY}", 404, True),
        ("POST", f"/app/{KEY}/{HASH}", 404, True),
        ("POST", "/app/", 404, True),
        ("POST", "/app/health/", 404, True),
        ("POST", f"/app/{KEY}/{HASH}/mcp/", 404, False),
        ("POST", f"/app/{KEY}/{HASH}/unknown", 404, False),
        ("POST", "/mcp", 404, False),
        ("GET", "/", 404, False),
        ("GET", MCP_PATH, 405, False),
        ("POST", "/app/health", 405, False),
    ],
    ids=[
        "valid",
        "wrong-key",
        "wrong-hash",
        "truncated-hash",
        "hash-uppercase",
        "swapped",
        "missing-hash",
        "key-only",
        "prefix-only-no-redirect",
        "app-root",
        "health-slash-no-redirect",
        "inner-trailing-slash-no-redirect",
        "inner-unknown",
        "unauthenticated-endpoint-absent",
        "root",
        "mcp-get-stream",
        "health-post",
    ],
)
def test_routing_auth_and_response_hygiene(
    tarpit_calls: list[float], method: str, path: str, status: int, tarpitted: bool
) -> None:
    with running() as client:
        response = client.request(method, path, json=INITIALIZE, headers=MCP_HEADERS)
    assert response.status_code == status
    assert tarpit_calls == ([30.0] if tarpitted else [])
    assert_security_headers(response)
    assert_no_secrets(response)
    if status == 200:
        assert SERVER_NAME in response.text
    if tarpitted:
        assert response.content == b""


def test_unhandled_error_is_a_bare_500() -> None:
    app = server_remote.create_app(KEY, SALT)

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError(f"internal detail {MCP_PATH}")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/boom")
    assert response.status_code == 500
    assert response.content == b""
    assert_security_headers(response)


@pytest.mark.parametrize("api_key", [KEY, None], ids=["keyed", "no-key"])
def test_health_is_public_and_minimal(
    api_key: str | None, tarpit_calls: list[float]
) -> None:
    with running(api_key=api_key) as client:
        response = client.get("/app/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "server": SERVER_NAME,
        "version": __version__,
    }
    assert_security_headers(response)
    assert_no_secrets(response)
    assert tarpit_calls == []


@pytest.mark.parametrize(
    ("api_key", "outcome"),
    [
        ("bad/key-0123456789abcdef", "exit"),
        ("has space-0123456789abcdef", "exit"),
        ("dots.key.0123456789abcdef", "exit"),
        ("semi;colon0123456789abcdef", "exit"),
        ("pct%2e%2e0123456789abcdef", "exit"),
        ("newline0123456789abcdef\n", "exit"),
        ("unicodeé٣-0123456789abcdef", "exit"),
        ("---___", "exit"),
        ("Zq7-x_9W", "warn"),
        ("Zq7-x_9", "warn-unredacted"),
        (KEY, "ok"),
    ],
    ids=[
        "slash",
        "space",
        "dots",
        "semicolon",
        "percent",
        "newline",
        "non-ascii",
        "no-alnum",
        "short-8-redacted",
        "short-7-not-redacted",
        "valid",
    ],
)
def test_api_key_validation(
    caplog: pytest.LogCaptureFixture, api_key: str, outcome: str
) -> None:
    key_hash = server_remote.compute_api_key_hash(api_key, SALT)
    with caplog.at_level(logging.INFO):
        if outcome == "exit":
            with pytest.raises(SystemExit) as exc:
                server_remote.create_app(api_key, SALT, host="0.0.0.0")
            message = str(exc.value.code)
            assert "MCP_API_KEY" in message
            assert api_key not in message
        else:
            server_remote.create_app(api_key, SALT, host="0.0.0.0")
            logging.getLogger("ita_mcp.probe").warning("probe %s %s", api_key, key_hash)
    assert ("too short" in caplog.text) is outcome.startswith("warn")
    # Below 8 characters the key is not masked (it would mangle ordinary log text);
    # the warning says so, and the 64-character hash is always masked.
    unredacted = outcome == "warn-unredacted"
    assert ("Log redaction is disabled" in caplog.text) is unredacted
    assert (api_key in caplog.text) is unredacted
    assert key_hash not in caplog.text


@pytest.mark.parametrize(
    ("api_key", "host", "mcp_status"),
    [
        (None, "0.0.0.0", None),
        (None, "::", None),
        (None, "192.168.1.10", None),
        (None, "example.com", None),
        ("", "0.0.0.0", None),
        (None, "127.0.0.1", 200),
        (None, "::1", 200),
        (None, "localhost", 200),
        # Accepted spellings are the ones run() normalises into a bindable host.
        (None, "[::1]", 200),
        (None, "LOCALHOST", 200),
        # Loopback in meaning but not bindable everywhere: refused up front (exit 1)
        # instead of passing the check and failing in uvicorn (exit 3).
        (None, "::ffff:127.0.0.1", None),
        (None, "::1%lo0", None),
        (None, "[[::1]]", None),
        (KEY, "0.0.0.0", 404),
    ],
    ids=[
        "no-key-any-v4",
        "no-key-any-v6",
        "no-key-lan",
        "no-key-hostname",
        "empty-key-any",
        "no-key-v4-loopback",
        "no-key-v6-loopback",
        "no-key-localhost",
        "no-key-v6-loopback-bracketed",
        "no-key-localhost-uppercase",
        "no-key-v4-mapped-loopback",
        "no-key-v6-loopback-zone",
        "no-key-double-brackets",
        "key-any",
    ],
)
def test_bind_policy_without_key_is_loopback_only(
    caplog: pytest.LogCaptureFixture,
    api_key: str | None,
    host: str,
    mcp_status: int | None,
) -> None:
    if mcp_status is None:
        with pytest.raises(SystemExit) as exc:
            server_remote.create_app(api_key, SALT, host=host)
        message = str(exc.value.code)
        assert "MCP_API_KEY" in message and host in message
        return
    with (
        caplog.at_level(logging.WARNING),
        running(api_key=api_key, host=host) as client,
    ):
        response = client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)
    assert response.status_code == mcp_status
    assert ("UNAUTHENTICATED" in caplog.text) is (api_key is None)
    if mcp_status == 200:
        assert SERVER_NAME in response.text
        assert_security_headers(response)


@pytest.mark.parametrize(
    ("target", "served"),
    [("mcp", 200), ("health", 200), ("unknown", 404)],
    ids=["mcp", "health", "unknown-path"],
)
@pytest.mark.parametrize(
    ("api_key", "headers", "blocked"),
    [
        (None, {"Host": "127.0.0.1:8000"}, None),
        (None, {"Host": "localhost:8000", "Origin": "http://localhost:3000"}, None),
        (None, {"Host": "attacker.example"}, 421),
        (None, {"Host": "127.0.0.1:8000", "Origin": "https://attacker.example"}, 403),
        (None, {"Host": "127.0.0.1:8000", "Origin": "null"}, 403),
        # A keyed server on loopback behind a local reverse proxy keeps the public Host
        (KEY, {"Host": "mcp.example.com"}, None),
    ],
    ids=[
        "loopback-host",
        "loopback-origin",
        "rebound-host",
        "foreign-origin",
        "null-origin",
        "keyed-proxied",
    ],
)
def test_host_origin_guard_covers_whole_app_only_without_key(
    tarpit_calls: list[float],
    api_key: str | None,
    headers: dict[str, str],
    blocked: int | None,
    target: str,
    served: int,
) -> None:
    # Without a key the guard wraps the whole app (health and the 404 handler too),
    # inside the security headers; with a key there is no guard and health is public.
    path = {
        "mcp": MCP_PATH if api_key else "/mcp",
        "health": "/app/health",
        "unknown": "/not-a-route",
    }[target]
    method = "POST" if target == "mcp" else "GET"
    with running(api_key=api_key, base_url="http://127.0.0.1:8000") as client:
        response = client.request(
            method, path, json=INITIALIZE, headers={**MCP_HEADERS, **headers}
        )
    assert response.status_code == (blocked or served)
    assert_security_headers(response)
    assert tarpit_calls == []
    if blocked is None and target == "health":
        assert response.json()["status"] == "healthy"


@pytest.mark.parametrize(
    ("env", "host", "port"),
    [
        ({}, "127.0.0.1", 8000),
        ({"HOST": " ", "PORT": ""}, "127.0.0.1", 8000),
        (
            {"MCP_API_KEY": KEY, "MD5_SALT": SALT, "HOST": "0.0.0.0", "PORT": "9001"},
            "0.0.0.0",
            9001,
        ),
        ({"HOST": " [::1]\t"}, "::1", 8000),
        ({"HOST": "LOCALHOST"}, "localhost", 8000),
    ],
    ids=[
        "defaults",
        "blank-means-default",
        "keyed-any-interface",
        "v6-trimmed-brackets-stripped",
        "localhost-lowercased",
    ],
)
def test_run_reads_env_and_never_logs_secrets(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    env: dict[str, str],
    host: str,
    port: int,
) -> None:
    for name in ("MCP_API_KEY", "MD5_SALT", "HOST", "PORT", "DEBUG"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        server_remote.uvicorn, "run", lambda app, **kwargs: calls.append(kwargs)
    )
    # The pre-bind check sees the one normalised host, before any URL is logged.
    checked: list[tuple[str, int, str]] = []
    monkeypatch.setattr(
        server_remote,
        "_check_bindable",
        lambda h, p: checked.append((h, p, caplog.text)),
    )
    caplog.set_level(logging.INFO)
    server_remote.run()
    if "MCP_API_KEY" in env:
        # A stray record on any logger, through the root handlers run() configured
        logging.getLogger("ita_mcp.probe").warning("request for %s", MCP_PATH)
    [kwargs] = calls
    assert (kwargs["host"], kwargs["port"]) == (host, port)
    [(checked_host, checked_port, logged_before_check)] = checked
    assert (checked_host, checked_port) == (host, port)
    assert "endpoint" not in logged_before_check
    url_host = f"[{host}]" if ":" in host else host
    assert f"Health check (public): http://{url_host}:{port}/app/health" in caplog.text
    assert kwargs["access_log"] is False
    assert kwargs["server_header"] is False
    assert KEY not in caplog.text
    assert HASH not in caplog.text


@pytest.fixture
def held_port() -> Iterator[int]:
    """A loopback port this test owns: a listening socket on a random free port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        yield sock.getsockname()[1]


def _entry_env(**overrides: str) -> dict[str, str]:
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in {"MCP_API_KEY", "MD5_SALT", "HOST", "PORT", "DEBUG"}
    }
    env.update(overrides)
    return env


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"HOST": "0.0.0.0"}, "MCP_API_KEY is not set"),
        ({"HOST": "10.1.2.3", "MCP_API_KEY": ""}, "MCP_API_KEY is not set"),
        (
            {"HOST": "0.0.0.0", "MCP_API_KEY": "bad/key-0123456789abcdef"},
            "invalid characters",
        ),
        ({"PORT": "eighty"}, "PORT"),
        # Pre-bind check: every refusal to start is exit 1 with one message.
        (
            {"HOST": " 127.0.0.1 ", "PORT": "{held_port}"},
            "Cannot listen on HOST='127.0.0.1' PORT={held_port}: ",
        ),
        (
            {"HOST": "a" * 64 + ".example", "MCP_API_KEY": KEY, "MD5_SALT": SALT},
            f"Cannot listen on HOST='{'a' * 64}.example' PORT=8000: ",
        ),
    ],
    ids=[
        "no-key-any",
        "empty-key-lan",
        "bad-key",
        "bad-port",
        "port-in-use",
        "label-over-63",
    ],
)
def test_entry_point_refuses_to_start(
    held_port: int, env: dict[str, str], expected: str
) -> None:
    env = {
        name: value.replace("{held_port}", str(held_port))
        for name, value in env.items()
    }
    expected = expected.replace("{held_port}", str(held_port))
    result = subprocess.run(
        [sys.executable, "-m", "src.server_remote"],
        cwd=REPO_ROOT,
        env=_entry_env(**env),
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 1
    assert expected in result.stderr
    assert "Traceback" not in result.stderr
    assert "MCP endpoint" not in result.stderr
    if env.get("MCP_API_KEY"):
        assert env["MCP_API_KEY"] not in result.stderr


class UvicornAccessLog:
    """Logs each request exactly as uvicorn's HTTP protocols do (`--access-log`)."""

    last_target = ""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_and_log(message: Any) -> None:
            if message["type"] == "http.response.start":
                target = get_path_with_query_string(scope)
                UvicornAccessLog.last_target = target
                logging.getLogger("uvicorn.access").info(
                    '%s - "%s %s HTTP/%s" %d',
                    get_client_addr(scope),
                    scope["method"],
                    target,
                    scope["http_version"],
                    message["status"],
                )
            await send(message)

        await self.app(scope, receive, send_and_log)


def _encoded(text: str, upper: bool = False, times: int = 1) -> str:
    encoded = "".join(f"%{b:02X}" if upper else f"%{b:02x}" for b in text.encode())
    for _ in range(times - 1):
        encoded = encoded.replace("%", "%25")
    return encoded


def _runs(secret: str, length: int = 12) -> set[str]:
    folded = secret.casefold()
    return {folded[i : i + length] for i in range(len(folded) - length + 1)}


SECRET_RUNS = _runs(KEY) | _runs(HASH)
NEAR_KEY, NEAR_HASH = KEY[:-1], HASH[:-1]
R = "[REDACTED]"


@pytest.mark.parametrize(
    ("path", "status", "logged"),
    [
        (MCP_PATH, 200, R),
        (f"/app/{_encoded(KEY)}/{HASH}/mcp", 200, R),
        (f"/app/{KEY}/{_encoded(HASH, upper=True)}/mcp", 200, R),
        (f"/app%2F{KEY}%2f{HASH}/mcp", 200, R),
        (f"/%2561pp/{_encoded(KEY, times=2)}/{_encoded(HASH, times=2)}/mcp", 200, R),
        (f"/app/{KEY.upper()}/{HASH}/mcp", 404, R),
        (f"/app/{NEAR_KEY}/{HASH}/mcp", 404, R),
        (f"/app/{KEY}/{NEAR_HASH}/mcp", 404, R),
        (f"/app/{KEY}/{HASH}", 404, R),
        (f"/app/health'{NEAR_KEY}/{NEAR_HASH}", 404, R),
        (f"/app;{NEAR_KEY}/{NEAR_HASH}", 404, R),
        (f"/?k={NEAR_KEY}", 404, R),
        (f"/app/health?x={KEY}", 405, R),
        ("/app/health", 405, "/app/health"),
    ],
    ids=[
        "exact",
        "key-encoded",
        "hash-encoded-upper-hex",
        "slashes-encoded",
        "double-encoded",
        "key-uppercase",
        "key-truncated",
        "hash-truncated",
        "prefix-only",
        "health-quote",
        "semicolon",
        "query",
        "health-query",
        "health",
    ],
)
def test_key_and_hash_never_logged(
    caplog: pytest.LogCaptureFixture, path: str, status: int, logged: str
) -> None:
    caplog.set_level(logging.INFO)
    caplog.set_level(TRACE_LOG_LEVEL, logger="uvicorn.asgi")
    app = server_remote.create_app(KEY, SALT)
    traced = MessageLoggerMiddleware(UvicornAccessLog(app))  # type: ignore[arg-type]
    with TestClient(traced, raise_server_exceptions=False) as client:
        response = client.post(path, json=INITIALIZE, headers=MCP_HEADERS)
        try:
            raise RuntimeError(f"failed on {MCP_PATH}")
        except RuntimeError:
            logging.getLogger("uvicorn.error").exception("Exception in ASGI app")
        error_log = logging.getLogger("uvicorn.error")
        target = UvicornAccessLog.last_target
        error_log.info('%s - "WebSocket %s" 403', "testclient:50000", target)
        error_log.warning("%(path)s", {"path": MCP_PATH})
        error_log.warning("%s%s", KEY[:4], KEY[4:])
    access = AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s')
    default = DefaultFormatter("%(levelprefix)s %(message)s", use_colors=False)
    server_side: dict[str, list[str]] = {}
    for record in caplog.records:
        if record.name.startswith("uvicorn"):
            formatter = access if record.name == "uvicorn.access" else default
            server_side.setdefault(record.name, []).append(formatter.format(record))
    assert response.status_code == status
    assert {"uvicorn.access", "uvicorn.asgi", "uvicorn.error"} <= server_side.keys()
    phrase = HTTPStatus(status).phrase
    assert server_side["uvicorn.access"] == [
        f'testclient:50000 - "POST {logged} HTTP/1.1" {status} {phrase}'
    ]
    assert f'testclient:50000 - "WebSocket {logged}" 403' in "\n".join(
        server_side["uvicorn.error"]
    )
    for message in [m for messages in server_side.values() for m in messages]:
        forms = [message]
        for _ in range(3):
            forms.append(urllib.parse.unquote(forms[-1]))
        for form in forms:
            folded = form.casefold()
            assert not [run for run in SECRET_RUNS if run in folded], form


@pytest.mark.parametrize("name", ["fastmcp", "fastmcp.server.http"])
def test_non_propagating_loggers_and_late_handlers_are_redacted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    # FastMCP's loggers do not propagate to the root and bring their own handlers, and
    # a handler can be added after startup: neither may ever see the key or hash.
    server_remote.create_app(KEY, SALT)
    fastmcp_logger = logging.getLogger("fastmcp")
    monkeypatch.setattr(fastmcp_logger, "propagate", False)
    stream = io.StringIO()
    late = logging.StreamHandler(stream)
    late.setFormatter(logging.Formatter("%(name)s %(message)s"))
    fastmcp_logger.addHandler(late)
    logger = logging.getLogger(name)
    try:
        logger.warning("request for %s", MCP_PATH)
        logger.warning("raw %s", MCP_PATH.encode())
        logger.warning(f"inline {MCP_PATH}")
        logger.warning("%r", {"path": _encoded(MCP_PATH)})
        try:
            raise RuntimeError(f"failed on {MCP_PATH}")
        except RuntimeError:
            logger.exception("handler crashed")
    finally:
        fastmcp_logger.removeHandler(late)
    late_text = stream.getvalue()
    assert late_text.count(R) >= 5, late_text
    # FastMCP's own (Rich) handlers write to stderr.
    for form in (late_text, capsys.readouterr().err):
        folded = form.casefold()
        assert not [run for run in SECRET_RUNS if run in folded], form


class Unprintable:
    def __str__(self) -> str:
        raise RuntimeError("no text")


def _log_with_stack(log: logging.Logger) -> None:
    # A frame whose file name carries the path secrets, printed by stack_info=True.
    code = compile("log.warning('stacked', stack_info=True)", f"<{MCP_PATH}>", "exec")
    exec(code, {"log": log})  # noqa: S102 - a frame named after the secret path


@pytest.mark.parametrize(
    ("emit", "expected"),
    [
        (
            lambda log: log.warning("payload %s", {"path": ["a", "b"]}),
            "payload {'path': ['a', 'b']}",
        ),
        (
            lambda log: log.warning(
                '%s - "%s %s HTTP/%s" %d', "c", "GET", ["x"], "1.1", 200
            ),
            'c - "GET [REDACTED] HTTP/1.1" 200',
        ),
        (
            lambda log: log.warning("payload %s", {"path": "/flights/search"}),
            "payload {'path': '/flights/search'}",
        ),
        (
            lambda log: log.warning("payload %s", {"path": MCP_PATH, "n": 1}),
            "payload {'path': '/app/[REDACTED]/[REDACTED]/mcp', 'n': 1}",
        ),
        (
            lambda log: log.warning(Unprintable()),
            "[unprintable log message: Unprintable]",
        ),
        (_log_with_stack, 'File "</app/[REDACTED]/[REDACTED]/mcp>"'),
    ],
    ids=[
        "unhashable-value",
        "access-line-unhashable-target",
        "dict-with-path-no-secret",
        "dict-with-path-secret",
        "msg-str-raises",
        "stack-info-secret",
    ],
)
def test_redaction_is_total_and_masks_by_content(
    emit: Any, expected: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # Only an ASGI scope (type http/websocket) gets the key-based path allowlist;
    # other values are masked by what they render to, and no value type makes the
    # factory drop the record. (logging.makeLogRecord sets its attributes after the
    # factory has run, like ``extra``: such records are not redacted.)
    server_remote.create_app(KEY, SALT)
    log = logging.getLogger("ita_mcp.probe")
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(handler)
    try:
        emit(log)
    finally:
        log.removeHandler(handler)
    text = stream.getvalue()
    assert expected in text, text
    assert "redaction failed" not in text
    assert "Logging error" not in capsys.readouterr().err
    assert not [run for run in SECRET_RUNS if run in text.casefold()], text


def test_stdio_entry_point_ignores_fastmcp_transport_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # FASTMCP_TRANSPORT=http / FASTMCP_HOST land in fastmcp.settings; the explicit
    # transport="stdio" must win so `python -m src.server` never serves unauthenticated HTTP.
    import fastmcp

    from src import server

    monkeypatch.setattr(fastmcp.settings, "transport", "http")
    monkeypatch.setattr(fastmcp.settings, "host", "0.0.0.0")
    started: list[str] = []

    async def stdio(**kwargs: Any) -> None:
        started.append("stdio")

    async def http(**kwargs: Any) -> None:
        started.append("http")

    monkeypatch.setattr(server.mcp, "run_stdio_async", stdio)
    monkeypatch.setattr(server.mcp, "run_http_async", http)
    server.run()
    assert started == ["stdio"]
