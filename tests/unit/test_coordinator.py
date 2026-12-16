"""Unit tests for the secondary state machine.

Author: DawsonLin
"""

from __future__ import annotations

import logging
import threading
import time

from weixin_failover.coordinator import Coordinator
from weixin_failover.protocol import STATE_ACTIVE, STATE_STANDBY, STATE_STOPPING


class FakeBridge:
    """Bridge controller whose behaviour each test controls."""

    def __init__(
        self,
        start_ok: bool = True,
        stop_ok: bool = True,
        active_after_stop: bool = False,
    ) -> None:
        """Configure the fake.

        Args:
            start_ok: Whether `start` reports success.
            stop_ok: Whether `stop` reports success.
            active_after_stop: Whether the service stays active after a stop.
        """
        self.start_ok = start_ok
        self.stop_ok = stop_ok
        self.active_after_stop = active_after_stop
        self.active = False
        self.start_calls = 0
        self.stop_calls = 0

    def start(self) -> bool:
        """Record a start attempt.

        Returns:
            bool: Configured result.
        """
        self.start_calls += 1
        if self.start_ok:
            self.active = True
        return self.start_ok

    def stop(self) -> bool:
        """Record a stop attempt.

        Returns:
            bool: Configured result.
        """
        self.stop_calls += 1
        if self.stop_ok:
            self.active = self.active_after_stop
        return self.stop_ok

    def is_active(self) -> bool:
        """Report the simulated service state.

        Returns:
            bool: Whether the fake service is active.
        """
        return self.active


class SlowBridge(FakeBridge):
    """Bridge whose state checks take long enough to expose a race.

    A real `systemctl is-active` call takes milliseconds, so two threads entering
    the release path overlap in practice. The delay makes that overlap
    deterministic in a test instead of depending on scheduling luck, and
    `entered` lets the test start the second thread only once the first one is
    already inside the release path.
    """

    def __init__(self) -> None:
        """Create the fake with an entry signal."""
        super().__init__()
        self.entered = threading.Event()

    def is_active(self) -> bool:
        """Report the simulated state after a short delay.

        Returns:
            bool: Whether the fake service is active.
        """
        self.entered.set()
        time.sleep(0.2)
        return self.active


def _coordinator(
    bridge: FakeBridge,
    now_ms: int = 0,
    failure_window_s: float = 20.0,
    takeover_delay_s: float = 10.0,
    retry_interval_s: float = 30.0,
) -> Coordinator:
    """Build a coordinator with a fixed clock.

    Args:
        bridge: Bridge controller.
        now_ms: Initial clock value.
        failure_window_s: Failure window in seconds.
        takeover_delay_s: Takeover delay in seconds.
        retry_interval_s: Seconds between start attempts after a failure.

    Returns:
        Coordinator: Configured coordinator.
    """
    return Coordinator(
        bridge=bridge,
        failure_window_s=failure_window_s,
        takeover_delay_s=takeover_delay_s,
        clock=lambda: now_ms,
        retry_interval_s=retry_interval_s,
    )


def test_starts_in_standby_and_permits_the_primary() -> None:
    """A fresh secondary holds nothing and lets the primary run."""
    coordinator = _coordinator(FakeBridge())
    assert coordinator.state == STATE_STANDBY
    assert coordinator.response().permits_start() is True


def test_heartbeats_keep_the_secondary_in_standby() -> None:
    """Continuous heartbeats never trigger a takeover."""
    bridge = FakeBridge()
    coordinator = _coordinator(bridge)
    for now in range(0, 60_000, 5_000):
        coordinator.record_heartbeat(now)
        coordinator.tick(now)
    assert coordinator.state == STATE_STANDBY
    assert bridge.start_calls == 0


def test_takeover_waits_for_window_plus_delay() -> None:
    """The takeover happens only after the window and the delay have elapsed."""
    bridge = FakeBridge()
    coordinator = _coordinator(bridge)
    coordinator.record_heartbeat(0)
    coordinator.tick(29_000)
    assert coordinator.state == STATE_STANDBY
    assert bridge.start_calls == 0
    coordinator.tick(30_000)
    assert coordinator.state == STATE_ACTIVE
    assert bridge.start_calls == 1


def test_takeover_is_measured_from_the_last_heartbeat() -> None:
    """A late heartbeat restarts the window instead of counting from boot."""
    bridge = FakeBridge()
    coordinator = _coordinator(bridge)
    coordinator.record_heartbeat(25_000)
    coordinator.tick(40_000)
    assert coordinator.state == STATE_STANDBY
    coordinator.tick(55_000)
    assert coordinator.state == STATE_ACTIVE


def test_fresh_secondary_does_not_take_over_before_the_primary_reports() -> None:
    """A just-booted secondary waits, so a restart cannot race the primary."""
    bridge = FakeBridge()
    coordinator = _coordinator(bridge, now_ms=0)
    coordinator.tick(10_000)
    assert coordinator.state == STATE_STANDBY
    assert bridge.start_calls == 0


def test_heartbeat_while_active_enters_stopping_and_stops_the_bridge() -> None:
    """A resumed heartbeat releases the bot before reporting standby."""
    bridge = FakeBridge()
    coordinator = _coordinator(bridge)
    coordinator.record_heartbeat(0)
    coordinator.tick(30_000)
    assert coordinator.state == STATE_ACTIVE
    coordinator.record_heartbeat(31_000)
    assert coordinator.state == STATE_STANDBY
    assert bridge.stop_calls == 1
    assert bridge.active is False


def test_stopping_never_reports_standby_while_the_bridge_is_active() -> None:
    """A stop that leaves the service active keeps the state at stopping."""
    bridge = FakeBridge(active_after_stop=True)
    coordinator = _coordinator(bridge)
    coordinator.record_heartbeat(0)
    coordinator.tick(30_000)
    coordinator.record_heartbeat(31_000)
    assert coordinator.state == STATE_STOPPING
    assert coordinator.response().permits_start() is False


def test_failed_stop_keeps_stopping_and_retries() -> None:
    """A failed stop is retried and never authorises the primary."""
    bridge = FakeBridge(stop_ok=False)
    coordinator = _coordinator(bridge)
    coordinator.record_heartbeat(0)
    coordinator.tick(30_000)
    coordinator.record_heartbeat(31_000)
    assert coordinator.state == STATE_STOPPING
    coordinator.tick(32_000)
    assert coordinator.state == STATE_STOPPING
    assert bridge.stop_calls == 2
    assert coordinator.response().permits_start() is False


def test_failed_start_keeps_standby_and_retries() -> None:
    """A failed start must not claim ownership, and it must be retried."""
    bridge = FakeBridge(start_ok=False)
    coordinator = _coordinator(bridge)
    coordinator.record_heartbeat(0)
    coordinator.tick(30_000)
    assert coordinator.state == STATE_STANDBY
    assert coordinator.response().permits_start() is True
    coordinator.tick(60_000)
    assert bridge.start_calls == 2


def test_failed_start_is_not_retried_on_every_tick() -> None:
    """A broken bridge unit must not be retried once per tick.

    A missing unit fails instantly, so retrying on every tick would call
    `systemctl start` once per second forever and flood the journal.
    """
    bridge = FakeBridge(start_ok=False)
    coordinator = _coordinator(bridge, retry_interval_s=30.0)
    coordinator.record_heartbeat(0)
    coordinator.tick(30_000)
    assert bridge.start_calls == 1
    for now in range(31_000, 60_000, 1_000):
        coordinator.tick(now)
    assert bridge.start_calls == 1
    coordinator.tick(60_000)
    assert bridge.start_calls == 2


def test_active_state_does_not_permit_the_primary() -> None:
    """While serving, the secondary forbids the primary from starting."""
    bridge = FakeBridge()
    coordinator = _coordinator(bridge)
    coordinator.record_heartbeat(0)
    coordinator.tick(30_000)
    response = coordinator.response()
    assert response.state == STATE_ACTIVE
    assert response.permits_start() is False


def test_response_reports_the_last_accepted_heartbeat() -> None:
    """The answer carries the time of the last accepted heartbeat."""
    coordinator = _coordinator(FakeBridge())
    coordinator.record_heartbeat(12_345)
    assert coordinator.response().last_heartbeat_ms == 12_345


def test_heartbeat_while_active_logs_the_yield_obligation(caplog) -> None:
    """A resumed heartbeat announces that the bot is being given back.

    The secondary yields because a live primary is the serving host, so the
    handover must be visible in the journal rather than silent.
    """
    bridge = FakeBridge()
    coordinator = _coordinator(bridge)
    coordinator.record_heartbeat(0)
    coordinator.tick(30_000)
    assert coordinator.state == STATE_ACTIVE
    with caplog.at_level(logging.WARNING):
        coordinator.record_heartbeat(31_000)
    assert "yielding the bot back to it" in caplog.text
    assert coordinator.state == STATE_STANDBY


def test_repeated_stop_failures_are_logged_once_per_retry_interval(caplog) -> None:
    """A unit that cannot stop must not write one error per tick.

    The stop is retried on every tick, but an unthrottled error would flood the
    journal once per second and bury the reason the handover is stuck.
    """
    bridge = FakeBridge(stop_ok=False)
    coordinator = _coordinator(bridge, retry_interval_s=30.0)
    coordinator.record_heartbeat(0)
    coordinator.tick(30_000)
    with caplog.at_level(logging.ERROR):
        coordinator.record_heartbeat(31_000)
        for now in range(32_000, 61_000, 1_000):
            coordinator.tick(now)
    assert bridge.stop_calls == 30
    assert caplog.text.count("bridge stop failed") == 1
    with caplog.at_level(logging.ERROR):
        coordinator.tick(61_000)
    assert caplog.text.count("bridge stop failed") == 2


def test_stop_failure_log_throttle_resets_after_a_successful_stop(caplog) -> None:
    """A later handover must be able to report its own stop failure.

    The throttle timestamp is cleared once the bot is released, so a failure in
    a subsequent handover is logged immediately instead of being suppressed by
    the previous one.
    """
    bridge = FakeBridge(stop_ok=False)
    coordinator = _coordinator(bridge, retry_interval_s=30.0)
    coordinator.record_heartbeat(0)
    coordinator.tick(30_000)
    with caplog.at_level(logging.ERROR):
        coordinator.record_heartbeat(31_000)
    assert caplog.text.count("bridge stop failed") == 1
    bridge.stop_ok = True
    coordinator.tick(32_000)
    assert coordinator.state == STATE_STANDBY
    bridge.stop_ok = False
    coordinator.tick(61_000)
    assert coordinator.state == STATE_ACTIVE
    with caplog.at_level(logging.ERROR):
        coordinator.record_heartbeat(62_000)
    assert caplog.text.count("bridge stop failed") == 2

def test_concurrent_heartbeat_and_tick_release_the_bot_once(caplog) -> None:
    """A heartbeat and a tick must not both release the bot.

    The HTTP handler thread records heartbeats while the main loop ticks, so the
    state machine is entered concurrently. Without a lock the second thread can
    pass the `active` check while the first one is still inside the release path,
    and both then run it: the service is stopped twice and the handover is logged
    twice. The bridge signals when the first thread has entered the release path,
    so the second thread is started at exactly the moment the race is open.
    """
    bridge = SlowBridge()
    coordinator = _coordinator(bridge)
    coordinator.record_heartbeat(0)
    coordinator.tick(30_000)
    assert coordinator.state == STATE_ACTIVE

    def heartbeat() -> None:
        """Record a heartbeat, entering the release path."""
        coordinator.record_heartbeat(31_000)

    with caplog.at_level(logging.INFO):
        first = threading.Thread(target=heartbeat)
        first.start()
        assert bridge.entered.wait(timeout=5), "the release path was never entered"
        second = threading.Thread(target=coordinator.tick, args=(31_000,))
        second.start()
        first.join()
        second.join()

    assert caplog.text.count("released the bot") == 1
    assert coordinator.state == STATE_STANDBY
