"""Unit tests for bridge service control.

Author: DawsonLin
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from weixin_failover.bridge_control import BridgeControl, BridgeControlError

STOP_MARKER_NAME = "stop.requested"


class FakeSystemctl:
    """Simulated service manager with scripted transitions."""

    def __init__(
        self,
        active: bool = False,
        start_works: bool = True,
        stop_works: bool = True,
        query_output: str | None = None,
    ) -> None:
        """Configure the fake.

        Args:
            active: Initial service state.
            start_works: Whether a start makes the service active.
            stop_works: Whether a stop makes the service inactive.
            query_output: Override for `is-active` output.
        """
        self.active = active
        self.start_works = start_works
        self.stop_works = stop_works
        self.query_output = query_output
        self.calls: list[list[str]] = []
        self.marker_existed_at_stop: bool | None = None
        self._state_dir: Path | None = None

    def bind_state_dir(self, state_dir: Path) -> None:
        """Attach the state directory so the fake can observe the marker.

        Args:
            state_dir: Bridge state directory.
        """
        self._state_dir = state_dir

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess:
        """Run one simulated command.

        Args:
            argv: Command and arguments.

        Returns:
            subprocess.CompletedProcess: Simulated result.
        """
        self.calls.append(list(argv))
        action = argv[1]
        if action == "is-active":
            if self.query_output is not None:
                return subprocess.CompletedProcess(argv, 0, self.query_output, "")
            state = "active" if self.active else "inactive"
            return subprocess.CompletedProcess(argv, 0 if self.active else 3, state, "")
        if action == "start":
            if self.start_works:
                self.active = True
            return subprocess.CompletedProcess(argv, 0, "", "")
        if action == "stop":
            marker = self._state_dir / STOP_MARKER_NAME if self._state_dir else None
            self.marker_existed_at_stop = bool(marker and marker.exists())
            if self.stop_works:
                self.active = False
            return subprocess.CompletedProcess(argv, 0, "", "")
        raise AssertionError(f"unexpected command: {argv}")


def _control(
    fake: FakeSystemctl,
    state_dir: Path,
    stop_timeout_s: float = 40.0,
    start_timeout_s: float = 30.0,
) -> BridgeControl:
    """Build a controller wired to the fake.

    Args:
        fake: Simulated service manager.
        state_dir: Bridge state directory, observed only to prove no marker is
            written.
        stop_timeout_s: Stop timeout in seconds.
        start_timeout_s: Start timeout in seconds.

    Returns:
        BridgeControl: Configured controller.
    """
    fake.bind_state_dir(state_dir)
    return BridgeControl(
        unit="topsailai-weixin.service",
        start_timeout_s=start_timeout_s,
        stop_timeout_s=stop_timeout_s,
        runner=fake,
        sleep=lambda _seconds: None,
    )


def test_start_confirms_the_observed_state(tmp_path: Path) -> None:
    """A start is reported only after the unit is observed active."""
    fake = FakeSystemctl(active=False)
    control = _control(fake, tmp_path)
    assert control.start() is True
    assert fake.active is True


def test_start_that_never_becomes_active_is_a_failure(tmp_path: Path) -> None:
    """A submitted start is not a running service."""
    fake = FakeSystemctl(active=False, start_works=False)
    control = _control(fake, tmp_path, start_timeout_s=0.0)
    assert control.start() is False


def test_stop_releases_the_bot_without_a_stop_marker(tmp_path: Path) -> None:
    """A stand-down must not write the operator's explicit-stop marker.

    The marker means "the operator wants the agent gone". Writing it here made a
    failover stand-down indistinguishable from an operator stop and terminated an
    agent that was mid-task.
    """
    fake = FakeSystemctl(active=True)
    control = _control(fake, tmp_path)
    assert control.stop() is True
    assert fake.marker_existed_at_stop is False
    assert not (tmp_path / STOP_MARKER_NAME).exists()
    assert fake.active is False


def test_stop_does_not_create_the_state_directory(tmp_path: Path) -> None:
    """A stand-down must not touch the bridge state directory at all."""
    state_dir = tmp_path / "absent"
    fake = FakeSystemctl(active=True)
    control = _control(fake, state_dir)
    assert control.stop() is True
    assert not state_dir.exists()


def test_stop_on_an_inactive_unit_is_not_an_error(tmp_path: Path) -> None:
    """An already stopped unit is the desired state, not a failure."""
    fake = FakeSystemctl(active=False)
    control = _control(fake, tmp_path)
    assert control.stop() is True
    assert not (tmp_path / STOP_MARKER_NAME).exists()


def test_stop_that_never_becomes_inactive_is_a_failure(tmp_path: Path) -> None:
    """A stop that leaves the unit active must not report success."""
    fake = FakeSystemctl(active=True, stop_works=False)
    control = _control(fake, tmp_path, stop_timeout_s=0.0)
    assert control.stop() is False


def test_unexpected_query_output_is_an_error(tmp_path: Path) -> None:
    """An unrecognised service state is reported instead of guessed."""
    fake = FakeSystemctl(query_output="banana")
    control = _control(fake, tmp_path)
    with pytest.raises(BridgeControlError):
        control.is_active()


def test_transitional_states_still_occupy_the_bot(tmp_path: Path) -> None:
    """`deactivating` may still consume a message, so it is not released."""
    fake = FakeSystemctl(query_output="deactivating")
    control = _control(fake, tmp_path)
    assert control.is_active() is True


def test_activating_still_occupies_the_bot(tmp_path: Path) -> None:
    """`activating` is about to poll, so it is not released either."""
    fake = FakeSystemctl(query_output="activating")
    control = _control(fake, tmp_path)
    assert control.is_active() is True


def test_settled_inactive_is_released(tmp_path: Path) -> None:
    """Only a settled `inactive` counts as released."""
    fake = FakeSystemctl(query_output="inactive")
    control = _control(fake, tmp_path)
    assert control.is_active() is False


def test_stop_waits_for_a_settled_inactive(tmp_path: Path) -> None:
    """A stop that only reaches `deactivating` must not report success."""
    fake = FakeSystemctl(active=True, stop_works=False, query_output="deactivating")
    control = _control(fake, tmp_path, stop_timeout_s=0.0)
    assert control.stop() is False


def test_start_does_not_accept_activating(tmp_path: Path) -> None:
    """A submitted start that is still `activating` is not a running service."""
    fake = FakeSystemctl(active=False, start_works=False, query_output="activating")
    control = _control(fake, tmp_path, start_timeout_s=0.0)
    assert control.start() is False


def test_stop_does_not_reissue_a_stop_while_deactivating(tmp_path: Path) -> None:
    """A unit already stopping is waited for, not stopped a second time."""
    fake = FakeSystemctl(active=True, query_output="deactivating")
    control = _control(fake, tmp_path, stop_timeout_s=0.0)
    assert control.stop() is False
    assert fake.marker_existed_at_stop is None
    assert not (tmp_path / STOP_MARKER_NAME).exists()
    assert ["systemctl", "stop", "topsailai-weixin.service"] not in fake.calls
