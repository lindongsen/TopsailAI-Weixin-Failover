"""Secondary decision logic: who owns the bot, and when to hand it over.

Author: DawsonLin
Purpose: Decide the secondary's state from heartbeat arrival times alone, with
the bridge controlled through an injected interface so the decision is testable
without systemd.
"""

from __future__ import annotations

import logging
import threading
from typing import Callable, Protocol

from .protocol import (
    STATE_ACTIVE,
    STATE_STANDBY,
    STATE_STOPPING,
    CoordinatorResponse,
    may_run,
)

LOGGER = logging.getLogger(__name__)

# A failed start is retried, but not on every tick. A missing or broken bridge
# unit would otherwise be retried once per second, which floods the journal and
# the service manager without ever succeeding.
DEFAULT_START_RETRY_INTERVAL_S = 30.0


class BridgeController(Protocol):
    """The only bridge operations the state machine may perform."""

    def start(self) -> bool:
        """Start the bridge service.

        Returns:
            bool: True when the service was observed active.
        """
        ...

    def stop(self) -> bool:
        """Stop the bridge service.

        Returns:
            bool: True when the service was observed inactive.
        """
        ...

    def is_active(self) -> bool:
        """Report whether the bridge service is currently active.

        Returns:
            bool: True when the service is running.
        """
        ...


class Coordinator:
    """Own the secondary's state and the bridge it controls.

    The failure window is measured from the last accepted heartbeat, or from
    process start when no heartbeat has arrived yet. Measuring from process start
    matters: a freshly booted secondary must not take over before the primary has
    had a chance to prove it is alive.
    """

    def __init__(
        self,
        bridge: BridgeController,
        failure_window_s: float,
        takeover_delay_s: float,
        clock: Callable[[], int],
        retry_interval_s: float = DEFAULT_START_RETRY_INTERVAL_S,
    ) -> None:
        """Create a coordinator in `standby`.

        Args:
            bridge: Bridge controller used to start and stop the service.
            failure_window_s: Seconds without a heartbeat before the primary is
                considered absent.
            takeover_delay_s: Extra seconds to wait after the failure window, so
                a brief outage does not trigger a takeover.
            clock: Callable returning the current time in milliseconds.
            retry_interval_s: Seconds between start attempts after a failed one.
                Without it a missing or broken bridge unit would be retried on
                every tick, which floods the journal and the service manager.
        """
        self._bridge = bridge
        self._failure_window_ms = int(failure_window_s * 1000)
        self._takeover_delay_ms = int(takeover_delay_s * 1000)
        self._retry_interval_ms = int(retry_interval_s * 1000)
        self._clock = clock
        self._last_heartbeat_ms = clock()
        self._next_start_attempt_ms = 0
        # Time of the last logged stop failure, or None before the first one. A
        # unit that cannot stop would otherwise write one error per tick forever.
        self._last_stop_error_log_ms: int | None = None
        self._state = STATE_STANDBY
        # The HTTP handler thread records heartbeats while the main loop ticks,
        # so every state transition and every bridge call must hold this lock.
        # Without it two threads can both observe `active` and both release the
        # bot, which stops the service twice and logs the handover twice.
        self._lock = threading.RLock()

    @property
    def state(self) -> str:
        """Return the current state.

        Returns:
            str: One of `active`, `stopping`, `standby`.
        """
        with self._lock:
            return self._state

    @property
    def last_heartbeat_ms(self) -> int:
        """Return the time of the last accepted heartbeat.

        Returns:
            int: Milliseconds since the epoch, or the process start time when no
            heartbeat has been accepted yet.
        """
        with self._lock:
            return self._last_heartbeat_ms

    def response(self) -> CoordinatorResponse:
        """Return the answer the primary receives.

        The state and the heartbeat time are read under one lock, so the answer
        can never pair a fresh state with a stale heartbeat time.

        Returns:
            CoordinatorResponse: Current state, last heartbeat time, and whether
            the primary may run.
        """
        with self._lock:
            return CoordinatorResponse(
                state=self._state,
                last_heartbeat_ms=self._last_heartbeat_ms,
                may_run=may_run(self._state),
            )

    def record_heartbeat(self, now_ms: int | None = None) -> None:
        """Accept a heartbeat and yield the bot back to a live primary.

        A heartbeat proves the primary is alive, and a live primary is the
        serving host. The secondary therefore yields: the state becomes
        `stopping` immediately and the bridge is released, so the primary is
        never told it may run while the secondary still holds the bot.

        Yielding is the secondary's obligation, not a courtesy. The primary may
        keep serving on its own evidence even while this host claims to be
        serving, so a secondary that refused to yield would leave two pollers on
        one bot account indefinitely.

        Args:
            now_ms: Current time in milliseconds; defaults to the injected clock.
        """
        now = self._clock() if now_ms is None else now_ms
        with self._lock:
            self._last_heartbeat_ms = now
            if self._state == STATE_ACTIVE:
                LOGGER.warning(
                    "primary is alive again (heartbeat at %d ms); yielding the bot "
                    "back to it",
                    now,
                )
                self._state = STATE_STOPPING
                self._attempt_stop(now)

    def tick(self, now_ms: int | None = None) -> None:
        """Advance the state machine.

        Args:
            now_ms: Current time in milliseconds; defaults to the injected clock.
        """
        now = self._clock() if now_ms is None else now_ms
        with self._lock:
            if self._state == STATE_STANDBY:
                self._maybe_take_over(now)
            elif self._state == STATE_STOPPING:
                self._attempt_stop(now)

    def _maybe_take_over(self, now_ms: int) -> None:
        """Start the bridge when the primary has been absent long enough.

        Args:
            now_ms: Current time in milliseconds.
        """
        silent_ms = now_ms - self._last_heartbeat_ms
        threshold_ms = self._failure_window_ms + self._takeover_delay_ms
        if silent_ms < threshold_ms:
            return
        if now_ms < self._next_start_attempt_ms:
            # A previous attempt failed and its retry interval has not elapsed.
            # Retrying on every tick would flood the journal and the service
            # manager while the bridge unit stays broken.
            return
        LOGGER.warning(
            "no heartbeat for %d ms (threshold %d ms); taking over",
            silent_ms,
            threshold_ms,
        )
        if self._bridge.start():
            self._state = STATE_ACTIVE
            LOGGER.warning(
                "took over the bot; last heartbeat was %d ms ago", silent_ms
            )
            return
        # A failed start must never look like ownership. Staying in standby keeps
        # the primary authorised, and the attempt is retried after the interval.
        self._next_start_attempt_ms = now_ms + self._retry_interval_ms
        LOGGER.error(
            "bridge start failed; staying in standby and retrying in %d ms",
            self._retry_interval_ms,
        )

    def _attempt_stop(self, now_ms: int) -> None:
        """Release the bot so a healthy primary can serve again.

        This is the secondary's half of the handover. A heartbeat proves the
        primary is alive, and a live primary is the serving host, so the
        secondary must give the bot back rather than keep it. The state becomes
        `standby` only after the service is observed inactive, because reporting
        `standby` while the bridge still polls would authorise the primary to
        start and produce two pollers.

        A stop that keeps failing is retried on every tick, but the error is
        logged at most once per retry interval. A unit that cannot stop would
        otherwise write one error per second forever and bury the reason.

        Args:
            now_ms: Current time in milliseconds, used to throttle the error log.
        """
        if self._bridge.is_active():
            if not self._bridge.stop():
                self._log_stop_failure(
                    now_ms,
                    "bridge stop failed; staying in stopping until it is inactive",
                )
                return
        if self._bridge.is_active():
            self._log_stop_failure(
                now_ms, "bridge still active after stop; staying in stopping"
            )
            return
        self._state = STATE_STANDBY
        self._last_stop_error_log_ms = None
        LOGGER.info("released the bot; reporting standby")

    def _log_stop_failure(self, now_ms: int, message: str) -> None:
        """Log a stop failure, at most once per retry interval.

        Args:
            now_ms: Current time in milliseconds.
            message: Failure description.
        """
        last = self._last_stop_error_log_ms
        if last is not None and now_ms - last < self._retry_interval_ms:
            return
        self._last_stop_error_log_ms = now_ms
        LOGGER.error("%s", message)
