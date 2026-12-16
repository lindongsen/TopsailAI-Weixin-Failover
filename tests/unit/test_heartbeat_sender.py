"""Unit tests for the primary heartbeat sender and startup gate.

Author: DawsonLin
"""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from weixin_failover.heartbeat_sender import (
    HeartbeatSender,
    SecondaryClient,
    SecondaryUnavailable,
    StartupGate,
)
from weixin_failover.protocol import STATE_ACTIVE, STATE_STANDBY, STATE_STOPPING

SECRET = "test-secret"


class FakeResponse(io.BytesIO):
    """Minimal context-managed response object."""

    def __enter__(self) -> "FakeResponse":
        """Enter the context.

        Returns:
            FakeResponse: This object.
        """
        return self

    def __exit__(self, *exc: object) -> bool:
        """Exit the context.

        Args:
            *exc: Exception details, ignored.

        Returns:
            bool: Always False.
        """
        return False


def _opener_returning(payload: dict) -> object:
    """Build an opener that answers with one JSON payload.

    Args:
        payload: JSON-serialisable body.

    Returns:
        object: Callable opener.
    """

    def opener(request: object, timeout: float) -> FakeResponse:
        """Return the canned payload.

        Args:
            request: Ignored request object.
            timeout: Ignored timeout.

        Returns:
            FakeResponse: Canned body.
        """
        return FakeResponse(json.dumps(payload).encode("utf-8"))

    return opener


def _opener_failing(error: Exception) -> object:
    """Build an opener that raises.

    Args:
        error: Exception to raise.

    Returns:
        object: Callable opener.
    """

    def opener(request: object, timeout: float) -> FakeResponse:
        """Raise the configured error.

        Args:
            request: Ignored request object.
            timeout: Ignored timeout.

        Raises:
            Exception: The configured error.
        """
        raise error

    return opener


def _client(opener: object) -> SecondaryClient:
    """Build a client wired to a fake opener.

    Args:
        opener: Callable opener.

    Returns:
        SecondaryClient: Configured client.
    """
    return SecondaryClient(
        base_url="http://192.0.2.10:18700",
        secret=SECRET,
        timeout_s=1.0,
        opener=opener,
    )


@pytest.mark.parametrize(
    ("state", "may_run", "expected_start"),
    [
        (STATE_STANDBY, True, True),
        (STATE_ACTIVE, False, False),
        (STATE_STOPPING, False, False),
    ],
)
def test_gate_follows_the_secondary_answer(
    state: str, may_run: bool, expected_start: bool
) -> None:
    """Only standby authorises a start; active and stopping do not."""
    client = _client(
        _opener_returning(
            {"state": state, "last_heartbeat_ms": 1, "may_run": may_run}
        )
    )
    decision = StartupGate(client).decide()
    assert decision.start is expected_start
    assert decision.degraded is False


def test_gate_starts_degraded_when_the_secondary_is_unreachable() -> None:
    """A secondary outage must never stop the primary from serving."""
    client = _client(_opener_failing(urllib.error.URLError("no route")))
    decision = StartupGate(client).decide()
    assert decision.start is True
    assert decision.degraded is True
    assert "unreachable" in decision.reason


def test_gate_starts_degraded_on_a_timeout() -> None:
    """A timeout is treated as unreachable, not as permission."""
    client = _client(_opener_failing(TimeoutError("timed out")))
    decision = StartupGate(client).decide()
    assert decision.start is True
    assert decision.degraded is True


def test_gate_starts_degraded_on_a_malformed_answer() -> None:
    """An unusable answer is not permission, but it does not block the start."""
    client = _client(_opener_returning({"state": STATE_STANDBY}))
    decision = StartupGate(client).decide()
    assert decision.start is True
    assert decision.degraded is True


def test_gate_refuses_a_contradictory_answer() -> None:
    """A claimed permission the state does not grant is a refusal."""
    client = _client(
        _opener_returning(
            {"state": STATE_ACTIVE, "last_heartbeat_ms": 1, "may_run": True}
        )
    )
    decision = StartupGate(client).decide()
    assert decision.start is False
    assert decision.degraded is False


def test_gate_refuses_an_unknown_state() -> None:
    """An unknown state fails closed instead of being guessed."""
    client = _client(
        _opener_returning(
            {"state": "future-state", "last_heartbeat_ms": 1, "may_run": True}
        )
    )
    decision = StartupGate(client).decide()
    assert decision.start is False


def test_heartbeat_success_is_reported() -> None:
    """An accepted heartbeat reports healthy."""
    sender = HeartbeatSender(
        _client(
            _opener_returning(
                {"state": STATE_STANDBY, "last_heartbeat_ms": 1, "may_run": True}
            )
        )
    )
    assert sender.send_once() is True
    assert sender.healthy is True


def test_heartbeat_failure_does_not_raise() -> None:
    """A failed heartbeat is reported, never raised, so the listener survives."""
    sender = HeartbeatSender(_client(_opener_failing(urllib.error.URLError("down"))))
    assert sender.send_once() is False
    assert sender.healthy is False


def test_heartbeat_recovers_after_a_failure() -> None:
    """A later success clears the failure state."""
    calls = {"count": 0}

    def opener(request: object, timeout: float) -> FakeResponse:
        """Fail once, then succeed.

        Args:
            request: Ignored request object.
            timeout: Ignored timeout.

        Returns:
            FakeResponse: Canned success body.
        """
        calls["count"] += 1
        if calls["count"] == 1:
            raise urllib.error.URLError("down")
        return FakeResponse(
            json.dumps(
                {"state": STATE_STANDBY, "last_heartbeat_ms": 1, "may_run": True}
            ).encode("utf-8")
        )

    sender = HeartbeatSender(_client(opener))
    assert sender.send_once() is False
    assert sender.send_once() is True
    assert sender.healthy is True


def test_client_rejects_a_non_json_body() -> None:
    """A non-JSON body is unusable, not an empty answer."""

    def opener(request: object, timeout: float) -> FakeResponse:
        """Return a non-JSON body.

        Args:
            request: Ignored request object.
            timeout: Ignored timeout.

        Returns:
            FakeResponse: Plain text body.
        """
        return FakeResponse(b"not json")

    with pytest.raises(SecondaryUnavailable, match="non-JSON"):
        _client(opener).permission()


def test_client_reports_an_http_error() -> None:
    """An HTTP error is reported as unavailable."""
    error = urllib.error.HTTPError(
        "http://192.0.2.10:18700/permission", 401, "unauthorized", {}, None
    )
    with pytest.raises(SecondaryUnavailable, match="HTTP 401"):
        _client(_opener_failing(error)).permission()
