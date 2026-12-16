"""Entry point: run the primary or the secondary role.

Author: DawsonLin
Purpose: Select one role from configuration, wire its collaborators, and run the
loop until a stop signal arrives. Every environment read happens here, once.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time
from typing import Callable

from .bridge_control import BridgeControl
from .config import Config, ConfigError, load_config
from .coordinator import Coordinator
from .heartbeat_sender import (
    HeartbeatSender,
    SecondaryClient,
    SecondaryUnavailable,
    StartupGate,
)
from .reachability import ReachabilityProbe
from .server import CoordinationServer

LOGGER = logging.getLogger("weixin_failover")

TICK_INTERVAL_S = 1.0


def _configure_logging(level: str) -> None:
    """Configure process logging.

    Args:
        level: Log level name.
    """
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )


def _now_ms() -> int:
    """Return the current time in milliseconds.

    Returns:
        int: Milliseconds since the epoch.
    """
    return int(time.time() * 1000)


class _Stopper:
    """Hold the stop flag shared by the loops and the signal handlers."""

    def __init__(self) -> None:
        """Create a stopper that is not yet stopped."""
        self._event = threading.Event()

    def request(self, signum: int | None = None) -> None:
        """Request a graceful stop.

        Args:
            signum: Signal number, when called from a handler.
        """
        if signum is not None:
            LOGGER.info("received signal %d; stopping", signum)
        self._event.set()

    @property
    def stopped(self) -> bool:
        """Report whether a stop was requested.

        Returns:
            bool: True when a stop was requested.
        """
        return self._event.is_set()

    def wait(self, timeout_s: float) -> bool:
        """Wait for a stop request.

        Args:
            timeout_s: Maximum seconds to wait.

        Returns:
            bool: True when a stop was requested during the wait.
        """
        return self._event.wait(timeout_s)


def _install_signal_handlers(stopper: _Stopper) -> None:
    """Route SIGTERM and SIGINT to a graceful stop.

    Args:
        stopper: Shared stop flag.
    """
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda received, _frame: stopper.request(received))


def run_primary(config: Config, stopper: _Stopper) -> int:
    """Run the primary role.

    Args:
        config: Validated configuration.
        stopper: Shared stop flag.

    Returns:
        int: Process exit code.
    """
    bridge = BridgeControl(unit=config.bridge_unit)
    client = SecondaryClient(
        base_url=config.secondary_url,
        secret=config.secret,
        timeout_s=config.request_timeout_s,
    )
    probe = ReachabilityProbe(
        host=config.wechat_probe_host,
        port=config.wechat_probe_port,
        timeout_s=config.wechat_probe_timeout_s,
        min_interval_s=config.wechat_probe_min_interval_s,
    )
    decision = StartupGate(client).decide()
    running = False
    if decision.start:
        running = bridge.start()
        if not running:
            LOGGER.error("listener start failed; retrying on the next tick")
    else:
        LOGGER.info("not starting the listener: %s", decision.reason)

    sender = HeartbeatSender(client)
    # Tracks whether the refusal to stand down was already logged, so a secondary
    # that keeps reporting a non-permitting state does not produce one warning per
    # tick for as long as the condition lasts.
    refusing_stand_down = False
    while not stopper.stopped:
        accepted = sender.send_once()
        if accepted:
            try:
                answer = client.permission()
            except SecondaryUnavailable as error:
                # The heartbeat succeeded but the follow-up query failed. That is
                # still a secondary problem, so the listener keeps its state.
                LOGGER.warning(
                    "permission query failed (%s); keeping the listener as it is",
                    error,
                )
                stopper.wait(config.heartbeat_interval_s)
                continue
            if answer.permits_start():
                # The secondary permits a start, so it holds nothing. The refusal
                # marker is cleared here rather than only on an actual start: a
                # marker left set would silence the warning for a later stand-down
                # request, and a silent refusal is the condition this whole check
                # exists to make visible.
                refusing_stand_down = False
                if not running:
                    LOGGER.info(
                        "secondary reports %s; starting the listener", answer.state
                    )
                    running = bridge.start()
            elif not answer.permits_start() and running:
                # A non-permitting answer is not enough to stop a host that can
                # still serve. The secondary's claim is the only thing that says
                # it is serving, and it may be wrong: its own egress can be
                # broken, its token stale, its cursor behind. Standing down on the
                # claim alone would take a healthy host out of service and leave
                # neither host serving, which is the opposite of the availability
                # priority this component exists to protect.
                result = probe.check()
                if result.reachable:
                    if not refusing_stand_down:
                        LOGGER.warning(
                            "secondary reports %s but %s is reachable (%s); keeping "
                            "the listener running and waiting for the secondary to "
                            "yield the bot",
                            answer.state,
                            probe.target,
                            result.reason,
                        )
                    refusing_stand_down = True
                else:
                    LOGGER.warning(
                        "secondary reports %s and %s is unreachable (%s); standing "
                        "down the listener",
                        answer.state,
                        probe.target,
                        result.reason,
                    )
                    stopped = bridge.stop()
                    running = not stopped
                    refusing_stand_down = False
        else:
            # A secondary outage must not stop the serving host. The listener
            # keeps its current state and the heartbeat is retried.
            LOGGER.debug("heartbeat failed; keeping the listener as it is")
        stopper.wait(config.heartbeat_interval_s)

    LOGGER.info("primary stopping; listener running=%s", running)
    if running:
        # The heartbeat proves this coordinator is alive, not that the bridge is.
        # Leaving the bridge polling after this process exits would let the
        # secondary take over while this host still consumes messages, so the
        # bridge is released here. Only the bot is released: the agent keeps
        # running and the next listener start adopts it.
        LOGGER.info("releasing the listener so a takeover cannot double-poll")
        if not bridge.stop():
            LOGGER.error(
                "could not stop %s on shutdown; the secondary may take over while "
                "this host still polls",
                config.bridge_unit,
            )
    return 0


def run_secondary(config: Config, stopper: _Stopper) -> int:
    """Run the secondary role.

    Args:
        config: Validated configuration.
        stopper: Shared stop flag.

    Returns:
        int: Process exit code.
    """
    bridge = BridgeControl(unit=config.bridge_unit)
    coordinator = Coordinator(
        bridge=bridge,
        failure_window_s=config.failure_window_s,
        takeover_delay_s=config.takeover_delay_s,
        clock=_now_ms,
        retry_interval_s=config.start_retry_interval_s,
    )
    server = CoordinationServer(
        coordinator=coordinator,
        secret=config.secret,
        address=config.listen_address,
        port=config.listen_port,
    )
    server.start()
    try:
        while not stopper.stopped:
            coordinator.tick()
            stopper.wait(TICK_INTERVAL_S)
    finally:
        server.stop()
        active = bridge.is_active()
        LOGGER.info(
            "secondary stopping; state=%s bridge_active=%s",
            coordinator.state,
            active,
        )
        if active:
            # The same rule applies on this side: once this coordinator stops
            # answering heartbeats, the primary may resume, so the bridge must
            # not keep polling here. Releasing it also releases the agent.
            LOGGER.info("releasing the listener so a resume cannot double-poll")
            if not bridge.stop():
                LOGGER.error(
                    "could not stop %s on shutdown; the primary may resume while "
                    "this host still polls",
                    config.bridge_unit,
                )
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run one role.

    Args:
        argv: Command-line arguments; defaults to `sys.argv[1:]`.

    Returns:
        int: Process exit code.
    """
    parser = argparse.ArgumentParser(
        prog="weixin-failover",
        description="Primary-secondary failover coordinator for the WeChat bridge",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        help="Log level name (default: INFO)",
    )
    args = parser.parse_args(argv)
    _configure_logging(args.log_level)
    try:
        config = load_config()
    except ConfigError as error:
        LOGGER.error("configuration error: %s", error)
        return 2
    stopper = _Stopper()
    _install_signal_handlers(stopper)
    if config.role == "primary":
        return run_primary(config, stopper)
    return run_secondary(config, stopper)


if __name__ == "__main__":
    sys.exit(main())
