"""Process-wide redaction of registered secrets from log records.

Shared by both entry points (``python -m src.server`` over stdio and
``python -m src.server_remote`` over HTTP) and the cache. Secrets (the MCP API key
and its path hash, the parts of ``DATABASE_URL`` that can carry a password) are
registered with ``register_secrets()``. From the first registration on, every record
a ``logging.Logger`` creates in this process is redacted as it is created, whichever
logger or handler later emits it.

Values shorter than ``MIN_REDACTED_LENGTH`` are never registered: masking a short
string everywhere would mangle every log line that happens to contain it.
"""

from __future__ import annotations

import base64
import logging
import re
import urllib.parse
from collections.abc import Mapping
from typing import Any

HEALTH_PATH = "/app/health"
REDACTED = "[REDACTED]"
# Secrets shorter than this are not masked in logs. Matching is case-insensitive, so
# a key such as "info" or "session" would rewrite ordinary words in every line; a key
# that short offers little secrecy anyway, and the 64-character hash, the half of the
# path a leaked key does not give away when MD5_SALT is set, is always masked.
MIN_REDACTED_LENGTH = 8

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
# An ASGI connection scope (a mapping whose "type" is one of these; uvicorn.asgi logs
# it at trace level) carries the raw request target, and near misses of the key
# (truncated, case-changed) are not caught by masking the exact secrets. Its path keys
# follow the allowlist; the query string, root path and headers (Referer, Host) are
# always replaced, whatever they hold. Any other mapping is masked by content.
_SCOPE_TYPES = ("http", "websocket")
_SCOPE_PATH_KEYS = frozenset({"path", "raw_path"})
_SCOPE_HIDDEN_KEYS = frozenset({"query_string", "root_path", "headers"})
_MAX_DECODES = 3


def _public_or_redacted(value: object) -> object:
    """value if it is an allowlisted target, else the redaction marker (same type).

    Only str and bytes can be allowlisted, so an unhashable value cannot raise here.
    """
    if isinstance(value, bytes):
        return value if value.decode("latin-1") in _PUBLIC_TARGETS else b"[REDACTED]"
    if isinstance(value, str) and value in _PUBLIC_TARGETS:
        return value
    return REDACTED


def _hidden(value: object) -> object:
    return b"[REDACTED]" if isinstance(value, bytes) else REDACTED


def _render(value: object) -> str | None:
    """str(value), or None when its __str__ raises."""
    try:
        return str(value)
    except Exception:
        return None


class _SecretRedactingFilter(logging.Filter):
    """Keeps request targets and the path secrets out of the logs.

    Allowlist, not pattern matching: the request target in uvicorn's request lines
    (access log; websocket lines on uvicorn.error) and the ``path``/``raw_path`` of a
    logged ASGI scope (uvicorn.asgi at trace level) are printed only if the raw
    target is exactly ``/app/health``; anything else, in any encoding, case, shape
    or type, becomes ``[REDACTED]``. The scope's query string, root path and headers
    are always replaced. Arguments keep their position and type, so uvicorn's
    AccessFormatter can still unpack client/method/path/version/status.

    Everything else (other messages and arguments, mappings that are not a scope,
    exception and stack text) has no structure to allowlist: there the exact key and
    hash are masked, case-insensitively and after up to three percent-decodes, in
    whatever the value renders to. If one survives in the formatted message (split
    across arguments, or produced by a ``%r`` repr) the record is flattened to its
    masked message. Redaction never raises on an argument's type or value; a message
    that cannot be rendered is replaced by a placeholder naming its type.
    """

    def __init__(self) -> None:
        super().__init__()
        self._secrets: set[str] = set()
        self._pattern = re.compile(r"(?!)")  # matches nothing until add()

    def add(self, *values: str) -> None:
        """Mask these values; those under MIN_REDACTED_LENGTH are ignored."""
        self._secrets.update(
            value for value in values if len(value) >= MIN_REDACTED_LENGTH
        )
        if not self._secrets:
            return  # an empty alternation would match everywhere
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
        masked = self._pattern.sub(REDACTED, text)
        for _ in range(_MAX_DECODES):  # only an encoded secret is left: decode it
            if not self._leaks(masked):
                break
            masked = self._pattern.sub(REDACTED, urllib.parse.unquote(masked))
        return masked

    def _redact_mapping(self, mapping: Mapping[Any, object]) -> dict[Any, object]:
        """An ASGI scope: allowlist the path, hide query/root/headers. Any other
        mapping: mask each value by content, whatever its key."""
        scope = mapping.get("type") in _SCOPE_TYPES
        redacted: dict[Any, object] = {}
        for key, item in mapping.items():
            if scope and key in _SCOPE_PATH_KEYS:
                redacted[key] = _public_or_redacted(item)
            elif scope and key in _SCOPE_HIDDEN_KEYS:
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
            try:
                return self._redact_mapping(value)
            except Exception:  # an odd mapping: mask what it renders to instead
                return self._redact_rendered(value)
        return self._redact_rendered(value)

    def _redact_rendered(self, value: object) -> object:
        """Mask the text a value renders to; keep the value if nothing changes."""
        text = _render(value)
        if text is None:  # unprintable: getMessage() fails too and filter() flattens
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
            # Normally stays a mapping; if it renders to masked text instead, the
            # "%(name)s" lookup fails below and the record is flattened.
            record.args = self._redact_arg(args)  # type: ignore[assignment]
        if isinstance(msg, str):
            # The format string is never percent-decoded: "%de" is a placeholder.
            record.msg = self._pattern.sub(REDACTED, msg)
        try:
            message: str | None = record.getMessage()
        except Exception:  # an arg does not fit its placeholder, or msg is unprintable
            message = None
        if message is None:
            text = _render(record.msg)
            if text is None:
                text = f"[unprintable log message: {type(record.msg).__qualname__}]"
            record.msg, record.args = self._mask(text), ()
        elif self._leaks(message):
            record.msg, record.args = self._mask(message), ()
        if record.exc_info:
            text = record.exc_text or logging.Formatter().formatException(
                record.exc_info
            )
            masked = self._mask(text)
            if masked != text:
                record.exc_text, record.exc_info = masked, None
        if isinstance(record.stack_info, str):
            record.stack_info = self._mask(record.stack_info)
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
    are set after the factory runs; no handler configured here formats them. For the
    same reason a record built by ``logging.makeLogRecord`` (attributes copied in
    after the factory, as socket/queue log receivers do) is not redacted; nothing in
    this process builds records that way.

    Redaction itself does not raise on any argument or message; the fail-closed
    fallback below is a last resort for a malformed record (for example an
    ``exc_info`` that cannot be formatted).
    """

    def __init__(self, base: Any) -> None:
        self._base = base

    def __call__(self, *args: Any, **kwargs: Any) -> logging.LogRecord:
        record: logging.LogRecord = self._base(*args, **kwargs)
        try:
            # Looked up per call, so tests can swap in a fresh filter.
            _redacting_filter.filter(record)
        except Exception:  # fail closed: never emit a record that was not redacted
            record.msg, record.args = "[log record dropped: redaction failed]", ()
            record.exc_info = record.exc_text = record.stack_info = None
        return record


def register_secrets(*secrets: str | None) -> None:
    """Redact these values from every log record from now on.

    Installs the record factory (once) even with nothing to register. Empty values
    and values shorter than MIN_REDACTED_LENGTH are ignored.
    """
    _redacting_filter.add(*(secret for secret in secrets if secret))
    if not isinstance(logging.getLogRecordFactory(), _RedactingRecordFactory):
        logging.setLogRecordFactory(
            _RedactingRecordFactory(logging.getLogRecordFactory())
        )


def url_secrets(url: str | None) -> list[str]:
    """The parts of a URL worth redacting: the URL, userinfo, path and query.

    The URL as given and without a trailing slash; the username and password raw
    and percent-decoded, and the Basic credential built from them; the path raw and
    decoded; the query string and each query value. Scheme, host and port are not
    secret and stay readable in other text: a URL that is nothing more than its
    origin is not registered at all.
    """
    if not url or url.rstrip("/") == safe_url(url):
        return []
    values = [url, url.rstrip("/")]
    try:
        parts = urllib.parse.urlsplit(url)
        username, password = parts.username, parts.password
    except ValueError:
        return values
    for part in (username, password):
        if part:
            values += [part, urllib.parse.unquote(part)]
    if username or password:
        userinfo = ":".join(urllib.parse.unquote(p or "") for p in (username, password))
        values += [userinfo, base64.b64encode(userinfo.encode()).decode()]
    path = parts.path.rstrip("/")
    if path:
        values += [path, urllib.parse.unquote(path)]
    if parts.query:
        values += [parts.query, urllib.parse.unquote(parts.query)]
        values += [value for _, value in urllib.parse.parse_qsl(parts.query)]
    return values


def safe_url(url: str | None) -> str:
    """``scheme://host[:port]`` of a URL: no userinfo, path, query or fragment."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:  # e.g. an unbalanced IPv6 bracket
        return "<invalid url>"
    host = parts.hostname or ""
    try:
        port = parts.port
    except ValueError:  # an out-of-range or non-numeric port is left out
        port = None
    if not parts.scheme or not host:
        return "<invalid url>"
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}" + (f":{port}" if port else "")
