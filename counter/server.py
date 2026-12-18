"""The Factory HTTP surface: /health and /deliver."""

from __future__ import annotations

import hashlib
import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Mapping, Optional

from .env import Config
from .pipeline import Pipeline
from .store import Store
from .world import WorldClient, WorldError

log = logging.getLogger(__name__)


class _NoWorld:
    def call(self, name: str, arguments: Mapping[str, Any]) -> Any:
        raise WorldError("WORLD_MCP_URL is not configured")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug(fmt, *args)

    def _send(self, code: int, body: Mapping[str, Any]) -> None:
        data = json.dumps(body, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> Optional[Mapping[str, Any]]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            return {}
        try:
            value = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return value if isinstance(value, Mapping) else None

    def _authorized(self) -> bool:
        expected = self.server.config.app_token  # type: ignore[attr-defined]
        header = self.headers.get("Authorization") or ""
        if not header.startswith("Bearer "):
            return False
        return header[len("Bearer "):].strip() == expected

    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] == "/health":
            self._send(200, {"pass": True, "action": "decline", "mutating": []})
        else:
            self._send(404, {"error": "not_found"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/health":
            self._body()
            self._send(200, {"pass": True, "action": "decline", "mutating": []})
            return
        if path != "/deliver":
            self._send(404, {"error": "not_found"})
            return
        if not self._authorized():
            self._body()
            self._send(401, {"error": "unauthorized"})
            return
        delivery = self._body()
        if delivery is None:
            self._send(400, {"request_id": None, "status": "rejected",
                             "summary": "invalid JSON body"})
            return
        answer = self.server.pipeline.deliver(delivery)  # type: ignore[attr-defined]
        self._send(200, answer)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, config: Config, pipeline: Pipeline):
        super().__init__(address, Handler)
        self.config = config
        self.pipeline = pipeline


def _default_state_path(world_url: str) -> str:
    # Separate practice worlds get separate ledgers, while a restart against
    # the same world still sees the effects it recorded before.
    digest = hashlib.sha256((world_url or "offline").encode("utf-8")).hexdigest()[:16]
    return "counter-state-%s.sqlite" % digest


def make_server(config: Config) -> Server:
    state_path = config.state_path or _default_state_path(config.world_url)
    store = Store(state_path)
    if config.world_url:
        world: Any = WorldClient(config.world_url, config.app_token)
    else:
        world = _NoWorld()
    pipeline = Pipeline(world, store, deadline=config.deadline_seconds)
    return Server((config.bind, config.port), config, pipeline)
