"""The world: an MCP Streamable-HTTP client and the three-layer result reader."""

from __future__ import annotations

import itertools
import json
import threading
from typing import Any, Callable, Dict, Mapping, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

PROTOCOL_VERSION = "2025-06-18"


class WorldError(RuntimeError):
    """The world answered in a way the app cannot use."""


class ToolError(RuntimeError):
    """A retryable world failure (normally service_unavailable / HTTP 503)."""

    def __init__(self, message: str, status: int = 503, code: str = "service_unavailable"):
        super().__init__(message)
        self.status = status
        self.code = code
        self.retryable = status in (429, 500, 502, 503, 504)


def _error_code(value: Any) -> Optional[str]:
    if isinstance(value, Mapping):
        code = value.get("code") or value.get("error")
        if isinstance(code, Mapping):
            code = code.get("code")
        return code if isinstance(code, str) else None
    if isinstance(value, str):
        return value
    return None


def _status_code(value: Any) -> Optional[int]:
    if isinstance(value, Mapping):
        for key in ("status", "http_status", "status_code"):
            number = value.get(key)
            if isinstance(number, int):
                return number
    return None


def _refusal(code: str, response: Any) -> Dict[str, Any]:
    result: Dict[str, Any] = {"refused": True, "error": code,
                              "response": response}
    if isinstance(response, Mapping):
        if "message" in response:
            result["message"] = response.get("message")
        if "error" in response and isinstance(response.get("error"), Mapping):
            result["response"] = response
    return result


def unwrap(value: Any) -> Any:
    """Read a world result from its three layers.

    An outage raises ToolError(503).  A business refusal is returned as data,
    with ``refused`` and ``error`` keys, because it is a decision not a crash.
    Unwrapping an already-unwrapped value is harmless.
    """
    if not isinstance(value, Mapping):
        return value

    # Already the refusal form produced below (or an inner business result).
    if value.get("refused") is True:
        return value

    has_data = "data" in value
    if not has_data:
        code = _error_code(value.get("error"))
        status = _status_code(value)
        if code == "service_unavailable" or status == 503:
            raise ToolError("world service unavailable", 503, code or "service_unavailable")
        if value.get("ok") is False:
            return _refusal(code or "error", value.get("error"))
        # A bare inner result: return it unchanged.
        return value

    data = value.get("data")
    if isinstance(data, Mapping) and ("response" in data or "tool" in data):
        status = data.get("status")
        response = data.get("response")
        if status == "error":
            code = (_error_code(response) or _error_code(value.get("error"))
                    or "error")
            if code == "service_unavailable" or _status_code(response) == 503:
                raise ToolError("world service unavailable", 503, code)
            return _refusal(code, response)
        return response

    if value.get("ok") is False:
        code = _error_code(value.get("error"))
        status = _status_code(value.get("error")) or _status_code(value)
        if code == "service_unavailable" or status == 503:
            raise ToolError("world service unavailable", 503, code or "service_unavailable")
        return _refusal(code or "error", value.get("error"))

    # The envelope's data is the result itself (a shape used by tests and by
    # some simple MCP servers).
    return data


def _jsonrpc_result(payload: Mapping[str, Any]) -> Any:
    if "error" in payload and payload.get("error"):
        error = payload["error"]
        code = _error_code(error)
        status = _status_code(error)
        if code == "service_unavailable" or status == 503:
            raise ToolError("world service unavailable", 503, code or "service_unavailable")
        raise WorldError("world JSON-RPC error: %s" % (error,))
    if "result" not in payload:
        raise WorldError("world answer has no result: %r" % (payload,))
    return payload["result"]


def _response_text(response: Any) -> Any:
    """Turn an MCP tool result into the JSON value inside its content."""
    if not isinstance(response, Mapping):
        return response
    content = response.get("content")
    if isinstance(content, list):
        texts = []
        for item in content:
            if isinstance(item, Mapping) and item.get("type") == "text":
                texts.append(item.get("text") or "")
        if texts:
            text = "\n".join(texts)
            try:
                return json.loads(text)
            except ValueError:
                return text
    if "structuredContent" in response:
        return response["structuredContent"]
    if "result" in response:
        return response["result"]
    return response


def _parse_body(body: bytes, content_type: str) -> Any:
    text = body.decode("utf-8", "replace").strip()
    if not text:
        return None
    if "text/event-stream" in (content_type or "") or text.startswith("event:") or text.startswith("data:"):
        data_lines = []
        for line in text.splitlines():
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        if not data_lines:
            raise WorldError("empty event stream")
        text = "\n".join(data_lines).strip()
    try:
        return json.loads(text)
    except ValueError:
        raise WorldError("world answer is not JSON: %r" % (text[:300],))


class _Session:
    def __init__(self) -> None:
        self.session_id: Optional[str] = None
        self.initialized = False


_SESSIONS: Dict[tuple, _Session] = {}
_SESSION_LOCK = threading.RLock()
_IDS = itertools.count(1)


def _headers(token: str, session: Optional[_Session] = None) -> Dict[str, str]:
    headers = {
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if session is not None and session.session_id:
        headers["Mcp-Session-Id"] = session.session_id
    return headers


def _post(url: str, token: str, message: Mapping[str, Any],
          session: Optional[_Session] = None, timeout: float = 20.0):
    request = Request(url, data=json.dumps(message).encode("utf-8"),
                      headers=_headers(token, session), method="POST")
    try:
        with urlopen(request, timeout=timeout) as answer:
            body = answer.read()
            content_type = answer.headers.get("Content-Type", "")
            session_id = answer.headers.get("Mcp-Session-Id")
            return answer.getcode(), body, content_type, session_id, answer.headers
    except HTTPError as exc:
        body = exc.read()
        content_type = exc.headers.get("Content-Type", "")
        if exc.code == 503:
            raise ToolError("world HTTP 503", 503)
        # A stale session is recoverable once by re-initializing.
        if exc.code in (400, 404, 409) and session is not None and session.initialized:
            raise _StaleSession()
        if exc.code in (429, 500, 502, 504):
            raise ToolError("world HTTP %s" % exc.code, exc.code)
        raise WorldError("world HTTP %s: %s" % (exc.code, body[:200]))
    except URLError as exc:
        raise ToolError("world unreachable: %s" % exc, 503)


class _StaleSession(Exception):
    pass


def _initialize(url: str, token: str, session: _Session) -> None:
    message = {
        "jsonrpc": "2.0",
        "id": next(_IDS),
        "method": "initialize",
        "params": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "counter", "version": "1.0"},
        },
    }
    _code, body, content_type, session_id, _headers_seen = _post(url, token, message)
    if session_id:
        session.session_id = session_id
    payload = _parse_body(body, content_type)
    if isinstance(payload, Mapping):
        _jsonrpc_result(payload)
    session.initialized = True

    note = {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}
    try:
        _post(url, token, note, session)
    except ToolError:
        raise
    except Exception:
        # Some servers answer 202 with an empty body; that is fine.  A failure
        # to acknowledge is not a reason to lose a usable session.
        pass


def _session_for(url: str, token: str) -> _Session:
    key = (url, token)
    with _SESSION_LOCK:
        session = _SESSIONS.get(key)
        if session is None:
            session = _Session()
            _SESSIONS[key] = session
        if not session.initialized:
            _initialize(url, token, session)
        return session


def mcp_transport(url: str, token: str, name: str,
                  arguments: Mapping[str, Any]) -> Any:
    """Call one tool over MCP Streamable HTTP and return its unwrapped result."""
    if not url:
        raise WorldError("WORLD_MCP_URL is not configured")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise WorldError("world URL must be HTTP(S)")

    session = _session_for(url, token)
    message = {
        "jsonrpc": "2.0",
        "id": next(_IDS),
        "method": "tools/call",
        "params": {"name": name, "arguments": dict(arguments)},
    }
    try:
        code, body, content_type, session_id, _h = _post(url, token, message, session)
    except _StaleSession:
        with _SESSION_LOCK:
            session.initialized = False
            session.session_id = None
            _initialize(url, token, session)
        code, body, content_type, session_id, _h = _post(url, token, message, session)
    if session_id:
        session.session_id = session_id
    if code in (202, 204) or not body.strip():
        return {}
    payload = _parse_body(body, content_type)
    result = _jsonrpc_result(payload)
    return unwrap(_response_text(result))


Transport = Callable[[str, str, str, Mapping[str, Any]], Any]


class WorldClient:
    """A small, exact-name client for the world's tools."""

    def __init__(self, url: str, token: str, transport: Optional[Transport] = None):
        parsed = urlparse(url or "")
        if parsed.scheme != "https":
            raise WorldError("world URL must be https")
        self.url = url
        self.token = token
        self._transport = transport or mcp_transport

    def call(self, name: str, arguments: Optional[Mapping[str, Any]] = None) -> Any:
        return self._transport(self.url, self.token, name, dict(arguments or {}))
