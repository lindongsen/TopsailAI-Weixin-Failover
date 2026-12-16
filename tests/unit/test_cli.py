"""Unit tests for the entry point.

Author: DawsonLin
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from weixin_failover import cli
from weixin_failover.config import ENV_PREFIX
from weixin_failover.heartbeat_sender import StartDecision


def _config(**overrides: object) -> SimpleNamespace:
    """Build the configuration attributes the roles read.

    Args:
        **overrides: Attributes to replace.

    Returns:
        SimpleNamespace: Stand-in configuration.
    """
    values: dict[str, object] = {
        "bridge_unit": "topsailai-weixin.service",
        "secondary_url": "http://127.0.0.1:1",
        "secret": "secret",
        "request_timeout_s": 1.0,
        "heartbeat_interval_s": 5.0,
        "failure_window_s": 30.0,
        "takeover_delay_s": 10.0,
        "start_retry_interval_s": 30.0,
        "listen_address": "127.0.0.1",
        "listen_port": 18700,
        "wechat_probe_host": "ilinkai.weixin.qq.com",
        "wechat_probe_port": 443,
        "wechat_probe_timeout_s": 1.0,
        "wechat_probe_min_interval_s": 30.0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class _FakeBridge:
    """Record the bridge calls made during a role's shutdown."""

    def __init__(self, active: bool = True, stop_result: bool = True) -> None:
        """Create a fake bridge.

        Args:
            active: Whether the bridge starts out running.
            stop_result: Value returned by `stop`.
        """
        self._active = active
        self._stop_result = stop_result
        self.stop_calls = 0
        self.start_calls = 0

    def start(self) -> bool:
        """Record a start.

        Returns:
            bool: Always True.
        """
        self.start_calls += 1
        self._active = True
        return True

    def stop(self) -> bool:
        """Record a stop.

        Returns:
            bool: The configured result.
        """
        self.stop_calls += 1
        if self._stop_result:
            self._active = False
        return self._stop_result

    def is_active(self) -> bool:
        """Report whether the bridge is running.

        Returns:
            bool: Current state.
        """
        return self._active


class _FakeServer:
    """Record the coordination server lifecycle."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        """Accept the real constructor arguments.

        Args:
            *args: Ignored positional arguments.
            **kwargs: Ignored keyword arguments.
        """
        self.started = False
        self.stopped = False

    def start(self) -> None:
        """Record a start."""
        self.started = True

    def stop(self) -> None:
        """Record a stop."""
        self.stopped = True


class _FakeCoordinator:
    """Provide the state and tick the secondary loop needs."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        """Accept the real constructor arguments.

        Args:
            *args: Ignored positional arguments.
            **kwargs: Ignored keyword arguments.
        """
        self.state = "standby"

    def tick(self) -> None:
        """Do nothing; the loop is stopped before it runs."""


def _stopped() -> cli._Stopper:  # noqa: SLF001 - the stopper is a collaborator
    """Return a stopper that is already stopped.

    Returns:
        _Stopper: A stopper whose loop exits immediately.
    """
    stopper = cli._Stopper()  # noqa: SLF001 - the stopper is a collaborator
    stopper.request()
    return stopper


def test_missing_configuration_exits_with_a_config_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A configuration error is reported as exit code 2, not a traceback."""
    monkeypatch.delenv(f"{ENV_PREFIX}_ROLE", raising=False)
    monkeypatch.delenv(f"{ENV_PREFIX}_SECRET", raising=False)
    assert cli.main([]) == 2


def test_primary_role_is_dispatched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The primary role runs the primary loop."""
    monkeypatch.setenv(f"{ENV_PREFIX}_ROLE", "primary")
    monkeypatch.setenv(f"{ENV_PREFIX}_SECRET", "secret")
    monkeypatch.setenv(f"{ENV_PREFIX}_SECONDARY_URL", "http://127.0.0.1:1")
    called: dict[str, bool] = {}

    def fake_primary(config: object, stopper: object) -> int:
        """Record the dispatch.

        Args:
            config: Ignored configuration.
            stopper: Ignored stopper.

        Returns:
            int: Zero.
        """
        called["primary"] = True
        return 0

    monkeypatch.setattr(cli, "run_primary", fake_primary)
    assert cli.main([]) == 0
    assert called.get("primary") is True


def test_secondary_role_is_dispatched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The secondary role runs the secondary loop."""
    monkeypatch.setenv(f"{ENV_PREFIX}_ROLE", "secondary")
    monkeypatch.setenv(f"{ENV_PREFIX}_SECRET", "secret")
    monkeypatch.setenv(f"{ENV_PREFIX}_LISTEN_ADDRESS", "127.0.0.1")
    called: dict[str, bool] = {}

    def fake_secondary(config: object, stopper: object) -> int:
        """Record the dispatch.

        Args:
            config: Ignored configuration.
            stopper: Ignored stopper.

        Returns:
            int: Zero.
        """
        called["secondary"] = True
        return 0

    monkeypatch.setattr(cli, "run_secondary", fake_secondary)
    assert cli.main([]) == 0
    assert called.get("secondary") is True


def test_stopper_reports_a_requested_stop() -> None:
    """A stop request is visible to the loops."""
    stopper = cli._Stopper()  # noqa: SLF001 - the stopper is the unit under test
    assert stopper.stopped is False
    stopper.request()
    assert stopper.stopped is True


def test_stopper_wait_times_out_without_a_request() -> None:
    """A wait returns False when no stop was requested."""
    stopper = cli._Stopper()  # noqa: SLF001 - the stopper is the unit under test
    assert stopper.wait(0.01) is False


def test_primary_releases_the_listener_on_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The primary stops its listener before exiting.

    The heartbeat proves the coordinator is alive, not the listener. Leaving the
    listener polling after this process exits would let the secondary take over
    while this host still consumes messages.
    """
    bridge = _FakeBridge(active=True)
    monkeypatch.setattr(cli, "BridgeControl", lambda **kwargs: bridge)
    monkeypatch.setattr(cli, "SecondaryClient", lambda **kwargs: object())
    monkeypatch.setattr(
        cli,
        "StartupGate",
        lambda client: SimpleNamespace(
            decide=lambda: StartDecision(start=True, degraded=False, reason="standby")
        ),
    )
    monkeypatch.setattr(cli, "HeartbeatSender", lambda client: object())

    assert cli.run_primary(_config(), _stopped()) == 0
    assert bridge.start_calls == 1
    assert bridge.stop_calls == 1
    assert bridge.is_active() is False


def test_primary_logs_a_failed_release(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A listener that will not stop is reported, not silently ignored."""
    bridge = _FakeBridge(active=True, stop_result=False)
    monkeypatch.setattr(cli, "BridgeControl", lambda **kwargs: bridge)
    monkeypatch.setattr(cli, "SecondaryClient", lambda **kwargs: object())
    monkeypatch.setattr(
        cli,
        "StartupGate",
        lambda client: SimpleNamespace(
            decide=lambda: StartDecision(start=True, degraded=False, reason="standby")
        ),
    )
    monkeypatch.setattr(cli, "HeartbeatSender", lambda client: object())

    with caplog.at_level(logging.ERROR, logger="weixin_failover"):
        assert cli.run_primary(_config(), _stopped()) == 0

    assert bridge.stop_calls == 1
    assert "could not stop" in caplog.text
    assert "still polls" in caplog.text


def test_primary_skips_the_release_when_the_listener_never_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A listener that was never started is not stopped on shutdown."""
    bridge = _FakeBridge(active=False)
    monkeypatch.setattr(cli, "BridgeControl", lambda **kwargs: bridge)
    monkeypatch.setattr(cli, "SecondaryClient", lambda **kwargs: object())
    monkeypatch.setattr(
        cli,
        "StartupGate",
        lambda client: SimpleNamespace(
            decide=lambda: StartDecision(start=False, degraded=False, reason="active")
        ),
    )
    monkeypatch.setattr(cli, "HeartbeatSender", lambda client: object())

    assert cli.run_primary(_config(), _stopped()) == 0
    assert bridge.start_calls == 0
    assert bridge.stop_calls == 0


def test_secondary_releases_the_listener_on_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The secondary stops its listener before exiting.

    Once this coordinator stops answering heartbeats the primary may resume, so
    a listener left polling here would double-poll the same bot.
    """
    bridge = _FakeBridge(active=True)
    server = _FakeServer()
    monkeypatch.setattr(cli, "BridgeControl", lambda **kwargs: bridge)
    monkeypatch.setattr(cli, "Coordinator", lambda **kwargs: _FakeCoordinator())
    monkeypatch.setattr(cli, "CoordinationServer", lambda **kwargs: server)

    assert cli.run_secondary(_config(), _stopped()) == 0
    assert server.started is True
    assert server.stopped is True
    assert bridge.stop_calls == 1
    assert bridge.is_active() is False


def test_secondary_logs_a_failed_release(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A listener that will not stop is reported on the secondary too."""
    bridge = _FakeBridge(active=True, stop_result=False)
    monkeypatch.setattr(cli, "BridgeControl", lambda **kwargs: bridge)
    monkeypatch.setattr(cli, "Coordinator", lambda **kwargs: _FakeCoordinator())
    monkeypatch.setattr(cli, "CoordinationServer", lambda **kwargs: _FakeServer())

    with caplog.at_level(logging.ERROR, logger="weixin_failover"):
        assert cli.run_secondary(_config(), _stopped()) == 0

    assert bridge.stop_calls == 1
    assert "could not stop" in caplog.text
    assert "still polls" in caplog.text


def test_secondary_skips_the_release_when_standing_by(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A secondary that never took over does not touch the listener."""
    bridge = _FakeBridge(active=False)
    monkeypatch.setattr(cli, "BridgeControl", lambda **kwargs: bridge)
    monkeypatch.setattr(cli, "Coordinator", lambda **kwargs: _FakeCoordinator())
    monkeypatch.setattr(cli, "CoordinationServer", lambda **kwargs: _FakeServer())

    assert cli.run_secondary(_config(), _stopped()) == 0
    assert bridge.stop_calls == 0


class _TickingStopper:
    """Stop the loop after a fixed number of waits."""

    def __init__(self, ticks: int) -> None:
        """Create a stopper that stops after `ticks` waits.

        Args:
            ticks: Number of loop iterations to allow.
        """
        self._remaining = ticks
        self._stopped = False

    def request(self, signum: int | None = None) -> None:
        """Request a stop.

        Args:
            signum: Ignored signal number.
        """
        self._stopped = True

    @property
    def stopped(self) -> bool:
        """Report whether a stop was requested.

        Returns:
            bool: True when the loop must exit.
        """
        return self._stopped

    def wait(self, timeout_s: float) -> bool:
        """Count one iteration and stop when the budget is spent.

        Args:
            timeout_s: Ignored timeout.

        Returns:
            bool: True when the loop must exit.
        """
        self._remaining -= 1
        if self._remaining <= 0:
            self._stopped = True
        return self._stopped


class _FakeSender:
    """Report every heartbeat as accepted."""

    def send_once(self) -> bool:
        """Report an accepted heartbeat.

        Returns:
            bool: Always True.
        """
        return True


class _FakeClient:
    """Answer the permission question with a fixed or scripted state."""

    def __init__(self, state: str | list[str]) -> None:
        """Create a client that reports `state`, or each entry of a sequence.

        Args:
            state: State the secondary claims, or a sequence of states consumed
                one per call. The last entry repeats once the sequence is spent.
        """
        self._states = [state] if isinstance(state, str) else list(state)
        self._index = 0

    def permission(self) -> object:
        """Return the next answer.

        Returns:
            object: Answer with the current state and its permission decision.
        """
        state = self._states[min(self._index, len(self._states) - 1)]
        self._index += 1
        return SimpleNamespace(
            state=state,
            permits_start=lambda: state == "standby",
        )


class _FakeProbe:
    """Report a fixed reachability answer and count the checks."""

    def __init__(self, reachable: bool) -> None:
        """Create a probe with a fixed answer.

        Args:
            reachable: Whether the probe reports the host as reachable.
        """
        self._reachable = reachable
        self.checks = 0
        self.target = "ilinkai.weixin.qq.com:443"

    def check(self) -> object:
        """Return the fixed answer.

        Returns:
            object: Result with the configured reachability.
        """
        self.checks += 1
        return SimpleNamespace(
            reachable=self._reachable,
            reason="probe reason",
            checked_at_ms=0,
        )


def _run_primary_with(
    monkeypatch: pytest.MonkeyPatch,
    bridge: _FakeBridge,
    probe: _FakeProbe,
    state: str,
    ticks: int,
) -> None:
    """Run the primary loop against fakes for a bounded number of ticks.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        bridge: Fake bridge to observe.
        probe: Fake probe to observe.
        state: State the secondary claims.
        ticks: Number of loop iterations to run.
    """
    monkeypatch.setattr(cli, "BridgeControl", lambda **kwargs: bridge)
    monkeypatch.setattr(cli, "SecondaryClient", lambda **kwargs: _FakeClient(state))
    monkeypatch.setattr(
        cli,
        "StartupGate",
        lambda client: SimpleNamespace(
            decide=lambda: StartDecision(start=True, degraded=False, reason="standby")
        ),
    )
    monkeypatch.setattr(cli, "HeartbeatSender", lambda client: _FakeSender())
    monkeypatch.setattr(cli, "ReachabilityProbe", lambda **kwargs: probe)
    cli.run_primary(_config(), _TickingStopper(ticks))


def test_primary_keeps_serving_when_wechat_is_reachable(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A reachable WeChat host outranks the secondary's claim that it is active.

    The secondary's answer is the only thing that says it is serving, and it can
    be wrong. Taking a host that can still serve out of service would leave
    neither host serving.
    """
    bridge = _FakeBridge(active=True)
    probe = _FakeProbe(reachable=True)

    with caplog.at_level(logging.WARNING, logger="weixin_failover"):
        _run_primary_with(monkeypatch, bridge, probe, "active", ticks=3)

    # The loop never stood down. The single stop call is the shutdown release
    # that every primary performs on exit, so it is not evidence of a stand-down.
    assert "standing down the listener" not in caplog.text
    assert bridge.stop_calls == 1
    assert probe.checks >= 1
    assert "keeping the listener running" in caplog.text
    # The refusal is logged once, not once per tick.
    assert caplog.text.count("keeping the listener running") == 1


def test_primary_stands_down_when_wechat_is_unreachable(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A host that cannot prove it can serve releases the bot."""
    bridge = _FakeBridge(active=True)
    probe = _FakeProbe(reachable=False)

    with caplog.at_level(logging.WARNING, logger="weixin_failover"):
        _run_primary_with(monkeypatch, bridge, probe, "active", ticks=2)

    assert bridge.stop_calls == 1
    assert bridge.is_active() is False
    assert "standing down the listener" in caplog.text


def test_primary_does_not_probe_before_it_has_a_listener(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A primary that never started has no serving state to protect.

    It must obey the secondary's `active` answer, because starting on top of an
    active secondary is the double-poll this seam exists to prevent.
    """
    bridge = _FakeBridge(active=False)
    probe = _FakeProbe(reachable=True)
    monkeypatch.setattr(cli, "BridgeControl", lambda **kwargs: bridge)
    monkeypatch.setattr(cli, "SecondaryClient", lambda **kwargs: _FakeClient("active"))
    monkeypatch.setattr(
        cli,
        "StartupGate",
        lambda client: SimpleNamespace(
            decide=lambda: StartDecision(start=False, degraded=False, reason="active")
        ),
    )
    monkeypatch.setattr(cli, "HeartbeatSender", lambda client: _FakeSender())
    monkeypatch.setattr(cli, "ReachabilityProbe", lambda **kwargs: probe)

    assert cli.run_primary(_config(), _TickingStopper(3)) == 0
    assert probe.checks == 0
    assert bridge.start_calls == 0
    assert bridge.stop_calls == 0


def test_primary_logs_the_refusal_again_after_the_secondary_yields(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A later stand-down request must not be silenced by an earlier refusal.

    The refusal marker suppresses one warning per continuous condition. If it
    were only cleared on an actual start, a secondary that yielded and then
    claimed `active` again would be refused silently, and a silent refusal is
    exactly the condition this check exists to make visible.
    """
    bridge = _FakeBridge(active=True)
    probe = _FakeProbe(reachable=True)

    with caplog.at_level(logging.WARNING, logger="weixin_failover"):
        _run_primary_with(
            monkeypatch, bridge, probe, ["active", "standby", "active"], ticks=3
        )

    assert "standing down the listener" not in caplog.text
    assert caplog.text.count("keeping the listener running") == 2
