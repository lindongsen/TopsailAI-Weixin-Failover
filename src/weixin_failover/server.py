"""Secondary HTTP endpoint: heartbeat intake and permission answers.

Author: DawsonLin
Purpose: Expose the one-way coordination seam as a single authenticated
endpoint bound to one management address, and answer with the coordinator's
current state.

The endpoint is deliberately thin. It authenticates, records the heartbeat, and
returns the state; every decision lives in the coordinator.
"""

from __future__ import annotations

import hmac
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .coordinator import Coordinator

LOGGER = logging.getLogger(__name__)

HEARTBEAT_PATH = "/heartbeat"
PERMISSION_PATH = "/permission"
SECRET_HEADER = "X-Failover-Secret"
MAX_BODY_BYTES = 4096


class _Handler(BaseHTTPRequestHandler):
    """Serve the two coordination operations."""

    server_version = "weixin-failover/1"
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
        """Handle a heartbeat or permission request."""
        self._dispatch(record_heartbeat=True)

    def do_GET(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
        """Handle a permission query without recording a heartbeat."""
        self._dispatch(record_heartbeat=False)

    def log_message(self, format: str, *args: Any) -> None:
        """Route the access log through the module logger.

        Args:
            format: Log format string.
            *args: Format arguments.
        """
        LOGGER.debug("coordination request: " + format, *args)

    def _dispatch(self, record_heartbeat: bool) -> None:
        """Authenticate, apply the operation, and answer.

        Args:
            record_heartbeat: Whether this request counts as proof of life.
        """
        coordinator: Coordinator = self.server.coordinator  # type: ignore[attr-defined]
        secret: str = self.server.secret  # type: ignore[attr-defined]

        if not self._authenticated(secret):
            # A rejected request changes no state. Otherwise suppressing
            # heartbeats would be enough to force a takeover.
            LOGGER.warning(
                "rejected unauthenticated %s request from %s",
                self.path,
                self.client_address[0],
            )
            self._send_json(401, {"error": "unauthorized"})
            return

        if self.path == HEARTBEAT_PATH:
            if not record_heartbeat:
                self._send_json(405, {"error": "heartbeat requires POST"})
                return
            coordinator.record_heartbeat()
            self._send_json(200, coordinator.response().to_dict())
            return

        if self.path == PERMISSION_PATH:
            self._send_json(200, coordinator.response().to_dict())
            return

        self._send_json(404, {"error": "unknown path"})

    def _authenticated(self, secret: str) -> bool:
        """Compare the presented secret in constant time.

        Args:
            secret: Configured shared secret.

        Returns:
            bool: True when the request carries the expected secret.
        """
        presented = self.headers.get(SECRET_HEADER, "")
        return hmac.compare_digest(presented, secret)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        """Send one JSON response.

        Args:
            status: HTTP status code.
            payload: JSON-serialisable body.
        """
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class CoordinationServer:
    """Run the coordination endpoint on one address."""

    def __init__(self, coordinator: Coordinator, secret: str, address: str, port: int) -> None:
        """Create the server without binding yet.

        Args:
            coordinator: State machine answering the requests.
            secret: Shared secret every request must present.
            address: Management address to bind; never every interface.
            port: TCP port to bind.
        """
        self._coordinator = coordinator
        self._secret = secret
        self._address = address
        self._port = port
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Bind and serve in a background thread."""
        httpd = ThreadingHTTPServer((self._address, self._port), _Handler)
        httpd.coordinator = self._coordinator  # type: ignore[attr-defined]
        httpd.secret = self._secret  # type: ignore[attr-defined]
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        self._thread.start()
        LOGGER.info(
            "coordination endpoint listening on %s:%d", self._address, self._port
        )

    def stop(self) -> None:
        """Stop serving and release the port."""
        if self._httpd is None:
            return
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._httpd = None
        self._thread = None
        LOGGER.info("coordination endpoint stopped")

    @property
    def bound_address(self) -> tuple[str, int]:
        """Return the address the server actually bound.

        Returns:
            tuple: Host and port, or the configured pair before binding.
        """
        if self._httpd is None:
            return (self._address, self._port)
        host, port = self._httpd.server_address[:2]
        return (str(host), int(port))
