"""Unit tests for the closed state vocabulary and response shape.

Author: DawsonLin
"""

from __future__ import annotations

import pytest

from weixin_failover.protocol import (
    STATE_ACTIVE,
    STATE_STANDBY,
    STATE_STOPPING,
    STATES,
    CoordinatorResponse,
    ProtocolError,
    may_run,
)


def test_vocabulary_is_closed_to_three_states() -> None:
    """The seam has exactly three states; a fourth would need both hosts."""
    assert STATES == {STATE_ACTIVE, STATE_STOPPING, STATE_STANDBY}


@pytest.mark.parametrize("state", [STATE_ACTIVE, STATE_STOPPING])
def test_non_standby_states_do_not_permit_a_start(state: str) -> None:
    """Only standby authorises the primary to run its listener."""
    assert may_run(state) is False


def test_standby_permits_a_start() -> None:
    """Standby is the only state that lets the primary poll."""
    assert may_run(STATE_STANDBY) is True


@pytest.mark.parametrize("state", ["", "unknown", "ACTIVE", "standby "])
def test_unknown_state_is_never_permission(state: str) -> None:
    """An unrecognised state fails closed instead of being guessed."""
    assert may_run(state) is False


def test_response_round_trips_through_the_wire_form() -> None:
    """The three agreed fields survive serialisation unchanged."""
    original = CoordinatorResponse(
        state=STATE_STANDBY, last_heartbeat_ms=1700000000000, may_run=True
    )
    parsed = CoordinatorResponse.from_dict(original.to_dict())
    assert parsed == original


def test_response_rejects_a_missing_field() -> None:
    """A partial answer is a protocol error, not a silent default."""
    with pytest.raises(ProtocolError):
        CoordinatorResponse.from_dict({"state": STATE_STANDBY})


def test_response_rejects_a_non_boolean_permission() -> None:
    """A truthy string must not be read as permission."""
    with pytest.raises(ProtocolError):
        CoordinatorResponse.from_dict(
            {"state": STATE_STANDBY, "last_heartbeat_ms": 1, "may_run": "yes"}
        )


def test_response_rejects_a_boolean_timestamp() -> None:
    """A bool is an int subclass, so it must be rejected explicitly."""
    with pytest.raises(ProtocolError):
        CoordinatorResponse.from_dict(
            {"state": STATE_STANDBY, "last_heartbeat_ms": True, "may_run": True}
        )


def test_contradictory_answer_fails_closed() -> None:
    """A claimed permission that the state does not grant is a refusal."""
    response = CoordinatorResponse(
        state=STATE_ACTIVE, last_heartbeat_ms=1, may_run=True
    )
    assert response.permits_start() is False


def test_consistent_answer_permits_a_start() -> None:
    """A standby answer with permission authorises the start."""
    response = CoordinatorResponse(
        state=STATE_STANDBY, last_heartbeat_ms=1, may_run=True
    )
    assert response.permits_start() is True
