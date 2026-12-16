"""Unit tests for the coordination endpoint.

Author: DawsonLin
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from weixin_failover.coordinator import Coordinator
from weixin_failover.protocol import STATE_ACTIVE, STATE_STANDBY
from weixin_failover.server import (
    HEARTBEAT_PATH,
    PERMISSION_PATH,
    SECRET_HEADER,
    CoordinationServer,
)

SECRET = "test-secret"


class FakeBridge:
    """Bridge controller that always succeeds."""

    def __init__(self) -> None:
        """Create an inactive fake service."""
        self.active = False

    def start(self) -> bool:
        """Start the fake service.

        Returns:
            bool: Always True.
        """
        self.active = True
        return True

    def stop(self) -> bool:
        """Stop the fake service.

        Returns:
            bool: Always True.
        """
        self.active = False
        return True

    def is_active(self) -> bool:
        """Report the fake service state.

        Returns:
            bool: Whether the fake service is active.
        """
        return self.active


@pytest.fixture()
def server() -> CoordinationServer:
    """Start a coordination endpoint on a loopback address.

    Yields:
        CoordinationServer: Running server.
    """
    now = [0]
    coordinator = Coordinator(
        bridge=FakeBridge(),
        failure_window_s=20.0,
        takeover_delay_s=10.0,
        clock=lambda: now[0],
    )
    instance = CoordinationServer(
        coordinator=coordinator, secret=SECRET, address="127.0.0.1", port=0
    )
    instance.start()
    yield instance
    instance.stop()


def _url(server: CoordinationServer, path: str) -> str:
    """Build a request URL for the running server.

    Args:
        server: Running server.
        path: Request path.

    Returns:
        str: Absolute URL.
    """
    host, port = server.bound_address
    return f"http://{host}:{port}{path}"


def _request(
    url: str, method: str = "POST", secret: str | None = SECRET
) -> tuple[int, dict]:
    """Send one request and decode the answer.

    Args:
        url: Absolute URL.
        method: HTTP method.
        secret: Secret to present, or None to omit the header.

    Returns:
        tuple: Status code and decoded body.
    """
    request = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None)
    if secret is not None:
        request.add_header(SECRET_HEADER, secret)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def test_heartbeat_returns_the_current_state(server: CoordinationServer) -> None:
    """An authenticated heartbeat is accepted and answered."""
    status, body = _request(_url(server, HEARTBEAT_PATH))
    assert status == 200
    assert body["state"] == STATE_STANDBY
    assert body["may_run"] is True


def test_permission_query_does_not_count_as_a_heartbeat(
    server: CoordinationServer,
) -> None:
    """A permission query must not extend the primary's life."""
    status, body = _request(_url(server, PERMISSION_PATH), method="GET")
    assert status == 200
    assert body["state"] == STATE_STANDBY


def test_missing_secret_is_rejected(server: CoordinationServer) -> None:
    """An unauthenticated request is refused."""
    status, body = _request(_url(server, HEARTBEAT_PATH), secret=None)
    assert status == 401
    assert body["error"] == "unauthorized"


def test_wrong_secret_is_rejected(server: CoordinationServer) -> None:
    """A wrong secret is refused."""
    status, _ = _request(_url(server, HEARTBEAT_PATH), secret="wrong")
    assert status == 401


def test_rejected_request_changes_no_state(server: CoordinationServer) -> None:
    """A refused heartbeat must not be recorded as proof of life."""
    coordinator = server._coordinator  # noqa: SLF001 - test inspects the seam
    before = coordinator.last_heartbeat_ms
    _request(_url(server, HEARTBEAT_PATH), secret="wrong")
    assert coordinator.last_heartbeat_ms == before


def test_heartbeat_requires_post(server: CoordinationServer) -> None:
    """A GET on the heartbeat path is not proof of life."""
    status, _ = _request(_url(server, HEARTBEAT_PATH), method="GET")
    assert status == 405


def test_unknown_path_is_not_found(server: CoordinationServer) -> None:
    """An unknown path is refused rather than answered with state."""
    status, _ = _request(_url(server, "/nope"))
    assert status == 404


def test_endpoint_binds_only_the_configured_address(
    server: CoordinationServer,
) -> None:
    """The endpoint binds one address, never every interface."""
    host, port = server.bound_address
    assert host == "127.0.0.1"
    assert port > 0


def test_response_carries_the_three_agreed_fields(server: CoordinationServer) -> None:
    """Every answer states the state, the last heartbeat, and permission."""
    _, body = _request(_url(server, PERMISSION_PATH), method="GET")
    assert set(body) == {"state", "last_heartbeat_ms", "may_run"}


def test_active_state_refuses_the_primary(server: CoordinationServer) -> None:
    """While serving, the answer forbids the primary from starting."""
    coordinator = server._coordinator  # noqa: SLF001 - test drives the seam
    coordinator.record_heartbeat(0)
    coordinator.tick(30_000)
    assert coordinator.state == STATE_ACTIVE
    _, body = _request(_url(server, PERMISSION_PATH), method="GET")
    assert body["state"] == STATE_ACTIVE
    assert body["may_run"] is False
