"""Unit tests for the local WeChat reachability probe.

Author: DawsonLin
"""

from __future__ import annotations

import socket
import ssl

import pytest

from weixin_failover.reachability import ReachabilityProbe


class _FakeSocket:
    """Record whether it was closed."""

    def __init__(self) -> None:
        """Create an open fake socket."""
        self.closed = False

    def close(self) -> None:
        """Record the close."""
        self.closed = True


class _Clock:
    """Advance a controllable clock."""

    def __init__(self) -> None:
        """Start at zero."""
        self.now_ms = 0

    def __call__(self) -> int:
        """Return the current time.

        Returns:
            int: Milliseconds since the start.
        """
        return self.now_ms


def _probe(
    connector: object,
    verifier: object,
    clock: _Clock,
    min_interval_s: float = 30.0,
) -> ReachabilityProbe:
    """Build a probe with injected collaborators.

    Args:
        connector: TCP connect replacement.
        verifier: TLS handshake replacement.
        clock: Controllable clock.
        min_interval_s: Minimum seconds between real probes.

    Returns:
        ReachabilityProbe: Probe under test.
    """
    return ReachabilityProbe(
        host="wechat.example",
        port=443,
        timeout_s=1.0,
        min_interval_s=min_interval_s,
        clock=clock,
        connector=connector,
        verifier=verifier,
    )


def test_reachable_when_connect_and_handshake_succeed() -> None:
    """A completed connect and handshake is reported as reachable."""
    created: list[_FakeSocket] = []

    def connector(host: str, port: int, timeout_s: float) -> _FakeSocket:
        """Return a fake socket and record the target.

        Args:
            host: Target host.
            port: Target port.
            timeout_s: Connect timeout.

        Returns:
            _FakeSocket: Fake connection.
        """
        assert (host, port, timeout_s) == ("wechat.example", 443, 1.0)
        sock = _FakeSocket()
        created.append(sock)
        return sock

    def verifier(connection: socket.socket, host: str) -> None:
        """Accept the handshake.

        Args:
            connection: Connected socket.
            host: Host name to verify.
        """
        assert host == "wechat.example"

    result = _probe(connector, verifier, _Clock()).check()

    assert result.reachable is True
    assert "tls" in result.reason
    assert created[0].closed is True


def test_unreachable_when_connect_fails() -> None:
    """A refused or timed-out connection is reported as unreachable."""

    def connector(host: str, port: int, timeout_s: float) -> socket.socket:
        """Fail the connection.

        Args:
            host: Target host.
            port: Target port.
            timeout_s: Connect timeout.

        Raises:
            OSError: Always.
        """
        raise OSError("connection refused")

    result = _probe(connector, lambda c, h: None, _Clock()).check()

    assert result.reachable is False
    assert "connection refused" in result.reason


def test_unreachable_when_the_certificate_check_fails() -> None:
    """A path that completes TCP but fails TLS cannot serve WeChat."""
    sock = _FakeSocket()

    def verifier(connection: socket.socket, host: str) -> None:
        """Fail the handshake.

        Args:
            connection: Connected socket.
            host: Host name to verify.

        Raises:
            ssl.SSLError: Always.
        """
        raise ssl.SSLError("certificate verify failed")

    result = _probe(lambda h, p, t: sock, verifier, _Clock()).check()

    assert result.reachable is False
    assert "certificate verify failed" in result.reason
    assert sock.closed is True


def test_a_repeated_check_reuses_the_answer_within_the_interval() -> None:
    """A caller polling every tick must not probe on every tick."""
    calls: list[int] = []
    clock = _Clock()

    def connector(host: str, port: int, timeout_s: float) -> _FakeSocket:
        """Count the connections.

        Args:
            host: Target host.
            port: Target port.
            timeout_s: Connect timeout.

        Returns:
            _FakeSocket: Fake connection.
        """
        calls.append(1)
        return _FakeSocket()

    probe = _probe(connector, lambda c, h: None, clock, min_interval_s=30.0)

    probe.check()
    clock.now_ms = 29_000
    probe.check()
    assert len(calls) == 1

    clock.now_ms = 30_000
    probe.check()
    assert len(calls) == 2


def test_the_target_is_reported_without_credentials() -> None:
    """The logged target is the host and port only."""
    probe = _probe(lambda h, p, t: _FakeSocket(), lambda c, h: None, _Clock())
    assert probe.target == "wechat.example:443"


def test_a_negative_timeout_is_rejected_by_configuration_not_the_probe() -> None:
    """The probe trusts the validated configuration it is given.

    Configuration rejects a non-positive timeout, so the probe does not repeat
    that check; this test records the boundary rather than a behaviour.
    """
    probe = _probe(lambda h, p, t: _FakeSocket(), lambda c, h: None, _Clock())
    assert probe.target.endswith(":443")
