"""Primary side: heartbeat sender and startup permission gate.

Author: DawsonLin
Purpose: Prove the primary is alive, and ask the secondary for permission before
starting the listener so a restart never produces two pollers.

Availability outranks strict single-owner safety by explicit decision. When the
secondary cannot be reached, the primary starts anyway and logs the degraded
condition, because a secondary outage must never stop the serving host.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable

from .protocol import CoordinatorResponse, ProtocolError

LOGGER = logging.getLogger(__name__)

HEARTBEAT_PATH = "/heartbeat"
PERMISSION_PATH = "/permission"
SECRET_HEADER = "X-Failover-Secret"


class SecondaryUnavailable(RuntimeError):
    """Raised when the secondary cannot be reached or answers unusably."""


@dataclass(frozen=True)
class StartDecision:
    """The outcome of the startup permission question."""

    start: bool
    degraded: bool
    reason: str


class SecondaryClient:
    """Talk to the secondary's coordination endpoint."""

    def __init__(
        self,
        base_url: str,
        secret: str,
        timeout_s: float,
        opener: Callable[..., object] | None = None,
    ) -> None:
        """Create a client.

        Args:
            base_url: Secondary base URL, for example
                `http://<secondary-address>:18700`.
            secret: Shared secret presented on every request.
            timeout_s: Per-request timeout in seconds.
            opener: Injectable `urlopen` replacement for tests.
        """
        self._base_url = base_url.rstrip("/")
        self._secret = secret
        self._timeout_s = timeout_s
        self._opener = opener or urllib.request.urlopen

    def heartbeat(self) -> CoordinatorResponse:
        """Send a heartbeat.

        Returns:
            CoordinatorResponse: The secondary's answer.

        Raises:
            SecondaryUnavailable: If the request fails or the answer is unusable.
        """
        return self._call(HEARTBEAT_PATH, "POST")

    def permission(self) -> CoordinatorResponse:
        """Ask whether the primary may run its listener.

        Returns:
            CoordinatorResponse: The secondary's answer.

        Raises:
            SecondaryUnavailable: If the request fails or the answer is unusable.
        """
        return self._call(PERMISSION_PATH, "GET")

    def _call(self, path: str, method: str) -> CoordinatorResponse:
        """Perform one request and parse the answer.

        Args:
            path: Request path.
            method: HTTP method.

        Returns:
            CoordinatorResponse: Parsed answer.

        Raises:
            SecondaryUnavailable: If the request fails or the answer is unusable.
        """
        url = f"{self._base_url}{path}"
        request = urllib.request.Request(
            url, method=method, data=b"" if method == "POST" else None
        )
        request.add_header(SECRET_HEADER, self._secret)
        try:
            with self._opener(request, timeout=self._timeout_s) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            raise SecondaryUnavailable(
                f"{method} {url} returned HTTP {error.code}"
            ) from error
        except (urllib.error.URLError, OSError, TimeoutError) as error:
            raise SecondaryUnavailable(f"{method} {url} failed: {error}") from error
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as error:
            raise SecondaryUnavailable(
                f"{method} {url} returned a non-JSON body"
            ) from error
        try:
            return CoordinatorResponse.from_dict(payload)
        except ProtocolError as error:
            raise SecondaryUnavailable(
                f"{method} {url} returned an unusable answer: {error}"
            ) from error


class StartupGate:
    """Decide whether the primary may start its listener."""

    def __init__(self, client: SecondaryClient) -> None:
        """Create the gate.

        Args:
            client: Client used to ask the secondary.
        """
        self._client = client

    def decide(self) -> StartDecision:
        """Ask the secondary and decide.

        Returns:
            StartDecision: Whether to start, whether the start is degraded, and
            the reason for the decision.
        """
        try:
            answer = self._client.permission()
        except SecondaryUnavailable as error:
            LOGGER.warning(
                "secondary unreachable (%s); starting without a confirmed "
                "permission, so a partition may leave both hosts polling",
                error,
            )
            return StartDecision(
                start=True,
                degraded=True,
                reason=f"secondary unreachable: {error}",
            )
        if answer.permits_start():
            LOGGER.info("secondary reports %s; starting the listener", answer.state)
            return StartDecision(
                start=True, degraded=False, reason=f"secondary reports {answer.state}"
            )
        LOGGER.info(
            "secondary reports %s; not starting the listener", answer.state
        )
        return StartDecision(
            start=False, degraded=False, reason=f"secondary reports {answer.state}"
        )


class HeartbeatSender:
    """Send heartbeats and report transitions, never stopping the listener."""

    def __init__(self, client: SecondaryClient) -> None:
        """Create a sender.

        Args:
            client: Client used to send heartbeats.
        """
        self._client = client
        self._healthy: bool | None = None

    @property
    def healthy(self) -> bool | None:
        """Return the last observed heartbeat health.

        Returns:
            bool | None: None before the first attempt, then the last result.
        """
        return self._healthy

    def send_once(self) -> bool:
        """Send one heartbeat and log a transition.

        A failure is logged and reported, never raised, because a secondary
        outage must not stop the host that is currently serving.

        Returns:
            bool: True when the heartbeat was accepted.
        """
        try:
            answer = self._client.heartbeat()
        except SecondaryUnavailable as error:
            if self._healthy is not False:
                LOGGER.warning(
                    "heartbeat failed (%s); the listener keeps running", error
                )
            self._healthy = False
            return False
        if self._healthy is not True:
            LOGGER.info("heartbeat accepted; secondary reports %s", answer.state)
        self._healthy = True
        return True
