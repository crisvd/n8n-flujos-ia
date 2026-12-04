"""HTTP wiring for the bridge. Single-threaded on purpose: the two repositories use SQLite connections
that must not be shared across threads, and an integration bridge for a pilot does not need more.

    BRIDGE_API_KEY=<16+ chars> python -m bridge.server
"""
from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

from .app import MAX_BODY_BYTES, Bridge, ConfigError, Settings


def make_handler(bridge: Bridge):
    class Handler(BaseHTTPRequestHandler):
        server_version = "bridge"
        sys_version = ""

        def _respond(self, status: int, payload: dict) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _serve(self) -> None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._respond(400, {"error": "invalid_input", "message": "bad Content-Length"})
            if length > MAX_BODY_BYTES:
                return self._respond(413, {"error": "too_large", "message": "request body too large"})
            body = self.rfile.read(length) if length else b""
            status, payload = bridge.handle(self.command, self.path, dict(self.headers.items()), body)
            self._respond(status, payload)

        do_GET = do_POST = _serve

        def log_message(self, fmt, *args):  # access log without query strings or bodies
            print(f"bridge: {self.command} {self.path.split('?', 1)[0]} -> {args[1] if len(args) > 1 else ''}",
                  file=sys.stderr)

    return Handler


def main() -> int:
    try:
        bridge = Bridge(Settings.from_env())
    except ConfigError as e:
        print(f"bridge: configuration error: {e}", file=sys.stderr)
        return 2
    host, port = os.getenv("BRIDGE_HOST", "127.0.0.1"), int(os.getenv("BRIDGE_PORT", "8088"))
    httpd = HTTPServer((host, port), make_handler(bridge))
    print(f"bridge: listening on http://{host}:{port}", file=sys.stderr)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
