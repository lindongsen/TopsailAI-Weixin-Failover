"""Bridge service control through the service manager only.

Author: DawsonLin
Purpose: Start, stop, and observe `topsailai-weixin.service` without signalling
any process directly, and without rewriting bridge configuration.

A stop here releases the bot, not the agent. The bridge distinguishes a restart
from an operator stop by an explicit marker file, and only `scripts/stop.sh`
writes that marker. This module therefore stops the unit without one, so the
listener reads the exit as a restart and preserves the agent: the target record
survives and the next listener start adopts the live process. Writing the marker
here would make a failover stand-down indistinguishable from an operator stop
and would terminate an agent that is mid-task.
"""

from __future__ import annotations

import logging
import subprocess
import time
from typing import Callable, Sequence

LOGGER = logging.getLogger(__name__)

DEFAULT_START_TIMEOUT_S = 30.0
DEFAULT_STOP_TIMEOUT_S = 40.0
POLL_INTERVAL_S = 0.5

# States in which the unit may still consume a message. `deactivating` is
# included deliberately: the listener is shutting down but its poll loop may
# still be running, so treating it as released would let the other host start
# while this one still polls.
_OCCUPIED_STATES = frozenset({"active", "activating", "deactivating", "reloading"})

# States in which the unit is settled and cannot consume a message.
_RELEASED_STATES = frozenset({"inactive", "failed", "unknown"})


class BridgeControlError(RuntimeError):
    """Raised when the service manager cannot be driven at all."""


class BridgeControl:
    """Drive one systemd unit and verify every transition by observation."""

    def __init__(
        self,
        unit: str,
        start_timeout_s: float = DEFAULT_START_TIMEOUT_S,
        stop_timeout_s: float = DEFAULT_STOP_TIMEOUT_S,
        runner: Callable[[Sequence[str]], subprocess.CompletedProcess] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Create a controller for one unit.

        Args:
            unit: systemd unit name.
            start_timeout_s: Seconds to wait for the unit to become active.
            stop_timeout_s: Seconds to wait for the unit to become inactive. It
                exceeds the unit's own stop timeout so a slow but successful stop
                is not reported as a failure.
            runner: Command runner, injectable for tests.
            sleep: Sleep function, injectable for tests.
        """
        self._unit = unit
        self._start_timeout_s = start_timeout_s
        self._stop_timeout_s = stop_timeout_s
        self._runner = runner or _run
        self._sleep = sleep

    def is_active(self) -> bool:
        """Report whether the unit may still be polling the bot.

        A transitional unit still owns the bot: `deactivating` means the listener
        is shutting down but may still consume a message, and `activating` means
        it is about to. Only a settled `inactive` or `failed` counts as released.
        Reporting a transitional state as released lets the other host start
        while this one still polls, which is the double-poll this class exists to
        prevent.

        Returns:
            bool: True when the unit is active or in a transitional state.

        Raises:
            BridgeControlError: If the service manager cannot be queried.
        """
        return self._query_state() in _OCCUPIED_STATES

    def _query_state(self) -> str:
        """Return the raw service state reported by the service manager.

        Returns:
            str: One of the recognised `systemctl is-active` states.

        Raises:
            BridgeControlError: If the output is not a recognised state.
        """
        result = self._runner(["systemctl", "is-active", self._unit])
        # `is-active` exits non-zero for an inactive unit, which is a valid
        # answer rather than a failure, so the exit code is not inspected here.
        state = (result.stdout or "").strip()
        if state in _OCCUPIED_STATES or state in _RELEASED_STATES:
            return state
        raise BridgeControlError(
            f"unexpected is-active output for {self._unit}: {state!r}"
        )

    def start(self) -> bool:
        """Start the unit and confirm it settled into `active`.

        A submitted start is not a running service, so the result is the observed
        state, not the exit code of `systemctl start`. `activating` is not
        accepted: the unit must reach `active` before it is reported as started.

        Returns:
            bool: True only when the unit was observed settled active.
        """
        LOGGER.info("starting %s", self._unit)
        result = self._runner(["systemctl", "start", self._unit])
        if result.returncode != 0:
            LOGGER.error(
                "systemctl start %s failed with %d: %s",
                self._unit,
                result.returncode,
                (result.stderr or "").strip(),
            )
            return False
        if self._wait_for_settled("active", timeout_s=self._start_timeout_s):
            LOGGER.info("%s is active", self._unit)
            return True
        LOGGER.error(
            "%s did not become active within %.0fs", self._unit, self._start_timeout_s
        )
        return False

    def stop(self) -> bool:
        """Stop the unit and confirm it settled inactive.

        No explicit-stop marker is written. That marker means "the operator wants
        the agent gone", and only `scripts/stop.sh` may express it. A failover
        stand-down releases the bot and leaves the agent running: the listener
        reads a marker-less exit as a restart, keeps the target record, and the
        next listener start adopts the live process.

        A unit that is already `deactivating` is simply waited for, because its
        stop is already underway.

        Returns:
            bool: True only when the unit was observed settled inactive.
        """
        state = self._query_state()
        if state in _RELEASED_STATES:
            LOGGER.info("%s is already inactive", self._unit)
            return True
        if state == "deactivating":
            LOGGER.info("%s is already stopping; waiting for it to settle", self._unit)
            return self._await_settled_inactive()
        LOGGER.info(
            "stopping %s without a stop marker so the agent survives", self._unit
        )
        result = self._runner(["systemctl", "stop", self._unit])
        if result.returncode != 0:
            LOGGER.error(
                "systemctl stop %s failed with %d: %s",
                self._unit,
                result.returncode,
                (result.stderr or "").strip(),
            )
            return False
        # A settled `inactive` is required, not merely "not active": a unit that
        # is still `deactivating` may consume one more message, so reporting the
        # stop as complete there would authorise the other host too early.
        if not self._await_settled_inactive():
            return False
        LOGGER.info("%s is inactive and the bot is released", self._unit)
        return True

    def _await_settled_inactive(self) -> bool:
        """Wait for the unit to settle inactive, logging a timeout.

        Returns:
            bool: True when the unit settled inactive within the stop timeout.
        """
        if self._wait_for_settled("inactive", timeout_s=self._stop_timeout_s):
            return True
        LOGGER.error(
            "%s did not settle inactive within %.0fs",
            self._unit,
            self._stop_timeout_s,
        )
        return False

    def _wait_for_settled(self, wanted: str, timeout_s: float) -> bool:
        """Poll the unit until it settles into the wanted state.

        Only a settled state counts. A transitional state such as `activating`
        or `deactivating` is not the wanted answer, because the unit has not yet
        reached the state the caller is about to rely on.

        Args:
            wanted: Wanted settled state, `active` or `inactive`.
            timeout_s: Maximum seconds to wait.

        Returns:
            bool: True when the wanted settled state was observed.
        """
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                if self._query_state() == wanted:
                    return True
            except BridgeControlError as error:
                LOGGER.warning("could not query %s: %s", self._unit, error)
            if time.monotonic() >= deadline:
                return False
            self._sleep(POLL_INTERVAL_S)


def _run(argv: Sequence[str]) -> subprocess.CompletedProcess:
    """Run one command without a shell.

    Args:
        argv: Command and arguments.

    Returns:
        subprocess.CompletedProcess: Captured result.
    """
    return subprocess.run(
        list(argv),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
