"""Typed configuration read once at the entry point.

Author: DawsonLin
Purpose: Convert process environment into an explicit configuration object, so
no business logic reads the environment and every value has a working default.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

ENV_PREFIX = "TOPSAILAI_WEIXIN_FAILOVER"

DEFAULT_HEARTBEAT_INTERVAL_S = 5.0
DEFAULT_FAILURE_WINDOW_S = 20.0
DEFAULT_TAKEOVER_DELAY_S = 10.0
DEFAULT_REQUEST_TIMEOUT_S = 3.0
DEFAULT_START_RETRY_INTERVAL_S = 30.0
DEFAULT_LISTEN_PORT = 18700
DEFAULT_BRIDGE_UNIT = "topsailai-weixin.service"

# The WeChat API host the bridge itself contacts, so a successful probe proves the
# path the bridge needs rather than generic internet access. This is a product
# default, not a site value: it is the SDK default the bridge already uses.
DEFAULT_WECHAT_PROBE_HOST = "ilinkai.weixin.qq.com"
DEFAULT_WECHAT_PROBE_PORT = 443
DEFAULT_WECHAT_PROBE_TIMEOUT_S = 3.0
DEFAULT_WECHAT_PROBE_MIN_INTERVAL_S = 30.0

# Addresses that bind every attached interface. The coordination seam must stay
# reachable only from the management network, so these are rejected outright.
_WILDCARD_ADDRESSES = frozenset({"0.0.0.0", "::", "[::]", "*"})


class ConfigError(ValueError):
    """Raised when configuration cannot produce a usable component."""


def _read_float(env: Mapping[str, str], name: str, default: float) -> float:
    """Read a positive float, falling back to the default when unset.

    Args:
        env: Environment mapping.
        name: Variable name without the prefix.
        default: Value used when the variable is unset or empty.

    Returns:
        float: Parsed positive value.

    Raises:
        ConfigError: If the value is not a positive number.
    """
    raw = env.get(f"{ENV_PREFIX}_{name}", "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{ENV_PREFIX}_{name} is not a number: {raw!r}") from exc
    if value <= 0:
        raise ConfigError(f"{ENV_PREFIX}_{name} must be positive: {raw!r}")
    return value


def _read_int(env: Mapping[str, str], name: str, default: int) -> int:
    """Read a positive integer, falling back to the default when unset.

    Args:
        env: Environment mapping.
        name: Variable name without the prefix.
        default: Value used when the variable is unset or empty.

    Returns:
        int: Parsed positive value.

    Raises:
        ConfigError: If the value is not a positive integer.
    """
    raw = env.get(f"{ENV_PREFIX}_{name}", "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{ENV_PREFIX}_{name} is not an integer: {raw!r}") from exc
    if value <= 0:
        raise ConfigError(f"{ENV_PREFIX}_{name} must be positive: {raw!r}")
    return value


def _read_text(env: Mapping[str, str], name: str, default: str) -> str:
    """Read a non-empty string, falling back to the default when unset.

    Args:
        env: Environment mapping.
        name: Variable name without the prefix.
        default: Value used when the variable is unset or empty.

    Returns:
        str: Configured value.
    """
    raw = env.get(f"{ENV_PREFIX}_{name}", "").strip()
    return raw or default


@dataclass(frozen=True)
class Config:
    """Explicit configuration for one role of the failover component."""

    role: str
    secret: str
    heartbeat_interval_s: float
    failure_window_s: float
    takeover_delay_s: float
    request_timeout_s: float
    start_retry_interval_s: float
    secondary_url: str
    listen_address: str
    listen_port: int
    bridge_unit: str
    wechat_probe_host: str
    wechat_probe_port: int
    wechat_probe_timeout_s: float
    wechat_probe_min_interval_s: float

    def validate(self) -> None:
        """Reject a configuration that cannot work.

        Raises:
            ConfigError: If a required value is missing or inconsistent.
        """
        if self.role not in {"primary", "secondary"}:
            raise ConfigError(f"unknown role: {self.role!r}")
        if not self.secret:
            raise ConfigError(
                f"{ENV_PREFIX}_SECRET must be set; an empty secret would let any "
                "host forge a heartbeat and silence the secondary"
            )
        if self.role == "primary" and not self.secondary_url:
            raise ConfigError(
                f"{ENV_PREFIX}_SECONDARY_URL must be set when role=primary"
            )
        if self.role == "secondary" and not self.listen_address:
            raise ConfigError(
                f"{ENV_PREFIX}_LISTEN_ADDRESS must be set when role=secondary; "
                "binding every interface is forbidden"
            )
        if self.role == "secondary" and self.listen_address in _WILDCARD_ADDRESSES:
            raise ConfigError(
                f"{ENV_PREFIX}_LISTEN_ADDRESS must name one management address, "
                f"not {self.listen_address!r}; binding every interface exposes the "
                "coordination seam to every attached network"
            )
        if self.failure_window_s <= self.heartbeat_interval_s:
            raise ConfigError(
                "failure window must exceed the heartbeat interval, otherwise a "
                "single missed heartbeat declares the primary absent"
            )


def load_config(env: Mapping[str, str] | None = None) -> Config:
    """Build a configuration from the environment.

    Args:
        env: Environment mapping; defaults to `os.environ`.

    Returns:
        Config: Validated configuration.

    Raises:
        ConfigError: If the environment cannot produce a usable component.
    """
    source = os.environ if env is None else env
    config = Config(
        role=_read_text(source, "ROLE", ""),
        secret=_read_text(source, "SECRET", ""),
        heartbeat_interval_s=_read_float(
            source, "HEARTBEAT_INTERVAL_S", DEFAULT_HEARTBEAT_INTERVAL_S
        ),
        failure_window_s=_read_float(
            source, "FAILURE_WINDOW_S", DEFAULT_FAILURE_WINDOW_S
        ),
        takeover_delay_s=_read_float(
            source, "TAKEOVER_DELAY_S", DEFAULT_TAKEOVER_DELAY_S
        ),
        request_timeout_s=_read_float(
            source, "REQUEST_TIMEOUT_S", DEFAULT_REQUEST_TIMEOUT_S
        ),
        start_retry_interval_s=_read_float(
            source, "START_RETRY_INTERVAL_S", DEFAULT_START_RETRY_INTERVAL_S
        ),
        secondary_url=_read_text(source, "SECONDARY_URL", ""),
        listen_address=_read_text(source, "LISTEN_ADDRESS", ""),
        listen_port=_read_int(source, "LISTEN_PORT", DEFAULT_LISTEN_PORT),
        bridge_unit=_read_text(source, "BRIDGE_UNIT", DEFAULT_BRIDGE_UNIT),
        wechat_probe_host=_read_text(
            source, "WECHAT_PROBE_HOST", DEFAULT_WECHAT_PROBE_HOST
        ),
        wechat_probe_port=_read_int(
            source, "WECHAT_PROBE_PORT", DEFAULT_WECHAT_PROBE_PORT
        ),
        wechat_probe_timeout_s=_read_float(
            source, "WECHAT_PROBE_TIMEOUT_S", DEFAULT_WECHAT_PROBE_TIMEOUT_S
        ),
        wechat_probe_min_interval_s=_read_float(
            source, "WECHAT_PROBE_MIN_INTERVAL_S", DEFAULT_WECHAT_PROBE_MIN_INTERVAL_S
        ),
    )
    config.validate()
    return config
