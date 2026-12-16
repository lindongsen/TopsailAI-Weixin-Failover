"""Local reachability probe for the WeChat API host.

Author: DawsonLin
Purpose: Answer one question the primary can answer without trusting the other
host: can this host still reach the WeChat API right now?

The probe is deliberately minimal. It opens one TCP connection to one configured
host and port, completes a TLS handshake with certificate verification, and
closes. It sends no credentials, no request body, and no bot traffic, so a
successful probe proves the network path and the trust chain the bridge needs and
proves nothing about the bot token, which is the bridge's business.

Two properties matter for a host on the public cloud:

- The target is one configured host and port, defaulting to the WeChat API host
  the bridge itself already contacts. There is no scanning, no port range, and no
  runtime-supplied endpoint beyond that one configured value.
- Probes are rate limited. A flapping secondary asks the same question on every
  tick, and an unthrottled probe would turn the primary into a repeated connector
  against a third party's host, which looks like abuse from a cloud address.

A failed probe is not evidence that WeChat is down; it is evidence that this host
cannot prove it can serve. The caller must treat it that way: an unprovable host
stands down, a provable host keeps serving.
"""

from __future__ import annotations

import logging
import socket
import ssl
import time
from dataclasses import dataclass
from typing import Callable

LOGGER = logging.getLogger(__name__)

DEFAULT_PROBE_HOST = "ilinkai.weixin.qq.com"
DEFAULT_PROBE_PORT = 443
DEFAULT_PROBE_TIMEOUT_S = 3.0
DEFAULT_PROBE_MIN_INTERVAL_S = 30.0


@dataclass(frozen=True)
class ProbeResult:
    """The outcome of one reachability check."""

    reachable: bool
    reason: str
    checked_at_ms: int


class ReachabilityProbe:
    """Decide whether this host can reach the WeChat API host.

    The result is cached for a minimum interval so a caller that asks on every
    tick does not produce a probe per tick. The cache is a throttle, not an
    authority: a cached answer is reused only to avoid repeating the same network
    operation, and it expires on its own.
    """

    def __init__(
        self,
        host: str = DEFAULT_PROBE_HOST,
        port: int = DEFAULT_PROBE_PORT,
        timeout_s: float = DEFAULT_PROBE_TIMEOUT_S,
        min_interval_s: float = DEFAULT_PROBE_MIN_INTERVAL_S,
        clock: Callable[[], int] | None = None,
        connector: Callable[[str, int, float], socket.socket] | None = None,
        verifier: Callable[[socket.socket, str], None] | None = None,
    ) -> None:
        """Create a probe.

        Args:
            host: WeChat API host to connect to.
            port: TCP port to connect to.
            timeout_s: Connect and handshake timeout in seconds.
            min_interval_s: Minimum seconds between two real probes. A shorter
                interval reuses the previous answer.
            clock: Callable returning the current time in milliseconds.
            connector: Injectable TCP connect function, for tests.
            verifier: Injectable TLS handshake function, for tests.
        """
        self._host = host
        self._port = port
        self._timeout_s = timeout_s
        self._min_interval_ms = int(min_interval_s * 1000)
        self._clock = clock or _now_ms
        self._connector = connector or _connect
        self._verifier = verifier or _verify_tls
        self._last: ProbeResult | None = None

    @property
    def target(self) -> str:
        """Return the probe target as `host:port`.

        Returns:
            str: Configured target, safe to log.
        """
        return f"{self._host}:{self._port}"

    def check(self) -> ProbeResult:
        """Report whether the WeChat API host is reachable.

        A previous answer is reused while it is younger than the minimum
        interval, so a caller polling every second does not probe every second.

        Returns:
            ProbeResult: Whether the host is reachable, why, and when it was
            checked.
        """
        now = self._clock()
        if self._last is not None and now - self._last.checked_at_ms < self._min_interval_ms:
            return self._last
        result = self._probe(now)
        self._last = result
        return result

    def _probe(self, now_ms: int) -> ProbeResult:
        """Perform one real probe.

        Args:
            now_ms: Current time in milliseconds.

        Returns:
            ProbeResult: Outcome of this probe.
        """
        connection: socket.socket | None = None
        try:
            connection = self._connector(self._host, self._port, self._timeout_s)
            self._verifier(connection, self._host)
        except (OSError, ssl.SSLError) as error:
            # A refused connection, a timeout, a DNS failure, and a failed
            # certificate check are all the same answer to the caller: this host
            # cannot prove it can serve. The reason is kept for the log.
            LOGGER.warning(
                "reachability probe to %s failed: %s: %s",
                self.target,
                type(error).__name__,
                error,
            )
            return ProbeResult(
                reachable=False,
                reason=f"{type(error).__name__}: {error}",
                checked_at_ms=now_ms,
            )
        finally:
            if connection is not None:
                try:
                    connection.close()
                except OSError:
                    # Closing a socket that already failed is not an error worth
                    # reporting; the probe result is already decided.
                    pass
        LOGGER.debug("reachability probe to %s succeeded", self.target)
        return ProbeResult(
            reachable=True, reason="tcp and tls handshake succeeded", checked_at_ms=now_ms
        )


def _now_ms() -> int:
    """Return the current time in milliseconds.

    Returns:
        int: Milliseconds since the epoch.
    """
    return int(time.time() * 1000)


def _connect(host: str, port: int, timeout_s: float) -> socket.socket:
    """Open one TCP connection.

    Args:
        host: Target host.
        port: Target port.
        timeout_s: Connect timeout in seconds.

    Returns:
        socket.socket: Connected socket.

    Raises:
        OSError: If the connection cannot be established.
    """
    return socket.create_connection((host, port), timeout=timeout_s)


def _verify_tls(connection: socket.socket, host: str) -> None:
    """Complete a TLS handshake with certificate verification.

    The bridge talks to WeChat over HTTPS, so a TCP connection alone is not
    enough: a path that completes TCP but fails the handshake cannot serve. The
    default context verifies the certificate chain and the host name, which also
    rejects an intercepting proxy.

    Args:
        connection: Connected socket.
        host: Host name to verify against the certificate.

    Raises:
        ssl.SSLError: If the handshake or the certificate check fails.
        OSError: If the handshake cannot be performed.
    """
    context = ssl.create_default_context()
    with context.wrap_socket(connection, server_hostname=host):
        # Entering the context performs the handshake; leaving it closes the
        # wrapped socket. No application data is exchanged.
        pass
