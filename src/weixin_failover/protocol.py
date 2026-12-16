"""Closed vocabulary and response shape for the primary-secondary seam.

Author: DawsonLin
Purpose: Define the only states the secondary may report and the exact response
shape the primary parses, so the two roles cannot drift apart.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

STATE_ACTIVE = "active"
STATE_STOPPING = "stopping"
STATE_STANDBY = "standby"

# The vocabulary is closed. A new state needs a coordinated change on both hosts.
STATES = frozenset({STATE_ACTIVE, STATE_STOPPING, STATE_STANDBY})

_PERMITTED_STATES = frozenset({STATE_STANDBY})


class ProtocolError(ValueError):
    """Raised when a coordination answer does not match the agreed shape."""


def may_run(state: str) -> bool:
    """Return whether the primary may run its listener in this state.

    An unknown state is never permission. The vocabulary is closed, so a value
    this build does not recognise is treated as "not permitted" rather than
    guessed, which keeps a newer secondary from silently authorising a start.

    Args:
        state: State reported by the secondary.

    Returns:
        bool: True only for `standby`.
    """
    return state in _PERMITTED_STATES


@dataclass(frozen=True)
class CoordinatorResponse:
    """The three facts every coordination answer carries."""

    state: str
    last_heartbeat_ms: int
    may_run: bool

    def to_dict(self) -> dict[str, Any]:
        """Return the wire form of this response.

        Returns:
            dict: JSON-serialisable mapping with the three agreed fields.
        """
        return {
            "state": self.state,
            "last_heartbeat_ms": self.last_heartbeat_ms,
            "may_run": self.may_run,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "CoordinatorResponse":
        """Parse an answer received from the secondary.

        Args:
            payload: Decoded JSON object.

        Returns:
            CoordinatorResponse: Parsed answer.

        Raises:
            ProtocolError: If a required field is missing or has the wrong type.
        """
        if not isinstance(payload, Mapping):
            raise ProtocolError("response is not an object")
        state = payload.get("state")
        if not isinstance(state, str):
            raise ProtocolError("state is missing or not a string")
        last = payload.get("last_heartbeat_ms")
        if not isinstance(last, int) or isinstance(last, bool):
            raise ProtocolError("last_heartbeat_ms is missing or not an integer")
        claimed = payload.get("may_run")
        if not isinstance(claimed, bool):
            raise ProtocolError("may_run is missing or not a boolean")
        return cls(state=state, last_heartbeat_ms=last, may_run=claimed)

    def permits_start(self) -> bool:
        """Return whether this answer authorises the primary to start.

        The explicit field and the state must agree. An answer that claims
        permission while reporting a state that does not permit it is treated as
        a refusal, so a contradictory or tampered answer fails closed.

        Returns:
            bool: True only when both the field and the state permit a start.
        """
        return self.may_run and may_run(self.state)
