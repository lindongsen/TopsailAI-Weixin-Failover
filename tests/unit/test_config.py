"""Unit tests for the configuration boundary.

Author: DawsonLin
"""

from __future__ import annotations

import pytest

from weixin_failover.config import (
    DEFAULT_FAILURE_WINDOW_S,
    DEFAULT_HEARTBEAT_INTERVAL_S,
    DEFAULT_START_RETRY_INTERVAL_S,
    ENV_PREFIX,
    ConfigError,
    load_config,
)


def _primary_env(**overrides: str) -> dict[str, str]:
    """Build a minimal valid primary environment.

    Args:
        **overrides: Values replacing the defaults.

    Returns:
        dict: Environment mapping.
    """
    env = {
        f"{ENV_PREFIX}_ROLE": "primary",
        f"{ENV_PREFIX}_SECRET": "shared-secret",
        f"{ENV_PREFIX}_SECONDARY_URL": "http://192.0.2.10:18700",
    }
    env.update(overrides)
    return env


def test_defaults_are_usable_without_tuning() -> None:
    """A minimal environment produces a working configuration."""
    config = load_config(_primary_env())
    assert config.heartbeat_interval_s == DEFAULT_HEARTBEAT_INTERVAL_S
    assert config.failure_window_s == DEFAULT_FAILURE_WINDOW_S
    assert config.start_retry_interval_s == DEFAULT_START_RETRY_INTERVAL_S
    assert config.bridge_unit == "topsailai-weixin.service"


def test_empty_secret_is_rejected() -> None:
    """An empty secret would let any host forge a heartbeat."""
    env = _primary_env()
    env[f"{ENV_PREFIX}_SECRET"] = ""
    with pytest.raises(ConfigError, match="SECRET"):
        load_config(env)


def test_unknown_role_is_rejected() -> None:
    """A role outside the two supported values cannot run."""
    env = _primary_env()
    env[f"{ENV_PREFIX}_ROLE"] = "tertiary"
    with pytest.raises(ConfigError, match="role"):
        load_config(env)


def test_primary_requires_a_secondary_url() -> None:
    """The primary has nowhere to send a heartbeat without a target."""
    env = _primary_env()
    env[f"{ENV_PREFIX}_SECONDARY_URL"] = ""
    with pytest.raises(ConfigError, match="SECONDARY_URL"):
        load_config(env)


def test_secondary_requires_a_bind_address() -> None:
    """Binding every interface is forbidden, so an address is mandatory."""
    env = {
        f"{ENV_PREFIX}_ROLE": "secondary",
        f"{ENV_PREFIX}_SECRET": "shared-secret",
    }
    with pytest.raises(ConfigError, match="LISTEN_ADDRESS"):
        load_config(env)


def test_failure_window_must_exceed_the_heartbeat_interval() -> None:
    """A window shorter than the interval declares the primary absent at once."""
    env = _primary_env(
        **{
            f"{ENV_PREFIX}_HEARTBEAT_INTERVAL_S": "10",
            f"{ENV_PREFIX}_FAILURE_WINDOW_S": "5",
        }
    )
    with pytest.raises(ConfigError, match="failure window"):
        load_config(env)


def test_non_numeric_interval_is_rejected() -> None:
    """A typo must fail loudly instead of silently using the default."""
    env = _primary_env(**{f"{ENV_PREFIX}_HEARTBEAT_INTERVAL_S": "five"})
    with pytest.raises(ConfigError, match="not a number"):
        load_config(env)


def test_negative_interval_is_rejected() -> None:
    """A negative interval would busy-loop the heartbeat."""
    env = _primary_env(**{f"{ENV_PREFIX}_HEARTBEAT_INTERVAL_S": "-1"})
    with pytest.raises(ConfigError, match="positive"):
        load_config(env)


def test_secondary_config_is_accepted() -> None:
    """A complete secondary environment loads without a secondary URL."""
    env = {
        f"{ENV_PREFIX}_ROLE": "secondary",
        f"{ENV_PREFIX}_SECRET": "shared-secret",
        f"{ENV_PREFIX}_LISTEN_ADDRESS": "192.0.2.10",
    }
    config = load_config(env)
    assert config.role == "secondary"
    assert config.listen_port == 18700


@pytest.mark.parametrize("wildcard", ["0.0.0.0", "::", "[::]", "*"])
def test_secondary_rejects_a_wildcard_bind_address(wildcard: str) -> None:
    """A wildcard bind would expose the coordination seam to every network."""
    env = {
        f"{ENV_PREFIX}_ROLE": "secondary",
        f"{ENV_PREFIX}_SECRET": "shared-secret",
        f"{ENV_PREFIX}_LISTEN_ADDRESS": wildcard,
    }
    with pytest.raises(ConfigError, match="LISTEN_ADDRESS"):
        load_config(env)


def test_reachability_defaults_are_usable_without_tuning() -> None:
    """The service starts with a working probe target and no configuration."""
    env = {
        f"{ENV_PREFIX}_ROLE": "primary",
        f"{ENV_PREFIX}_SECRET": "shared-secret",
        f"{ENV_PREFIX}_SECONDARY_URL": "http://192.0.2.20:18700",
    }
    config = load_config(env)
    assert config.wechat_probe_host == "ilinkai.weixin.qq.com"
    assert config.wechat_probe_port == 443
    assert config.wechat_probe_timeout_s == 3.0
    assert config.wechat_probe_min_interval_s == 30.0


def test_reachability_values_are_read_from_the_environment() -> None:
    """Every probe value can be overridden for a different deployment."""
    env = {
        f"{ENV_PREFIX}_ROLE": "primary",
        f"{ENV_PREFIX}_SECRET": "shared-secret",
        f"{ENV_PREFIX}_SECONDARY_URL": "http://192.0.2.20:18700",
        f"{ENV_PREFIX}_WECHAT_PROBE_HOST": "wechat.example",
        f"{ENV_PREFIX}_WECHAT_PROBE_PORT": "8443",
        f"{ENV_PREFIX}_WECHAT_PROBE_TIMEOUT_S": "1.5",
        f"{ENV_PREFIX}_WECHAT_PROBE_MIN_INTERVAL_S": "60",
    }
    config = load_config(env)
    assert config.wechat_probe_host == "wechat.example"
    assert config.wechat_probe_port == 8443
    assert config.wechat_probe_timeout_s == 1.5
    assert config.wechat_probe_min_interval_s == 60.0


@pytest.mark.parametrize(
    "name,value",
    [
        ("WECHAT_PROBE_PORT", "0"),
        ("WECHAT_PROBE_PORT", "not-a-number"),
        ("WECHAT_PROBE_TIMEOUT_S", "0"),
        ("WECHAT_PROBE_MIN_INTERVAL_S", "-1"),
    ],
)
def test_an_unusable_reachability_value_is_a_startup_error(
    name: str, value: str
) -> None:
    """A bad probe value fails loudly instead of silently probing wrongly."""
    env = {
        f"{ENV_PREFIX}_ROLE": "primary",
        f"{ENV_PREFIX}_SECRET": "shared-secret",
        f"{ENV_PREFIX}_SECONDARY_URL": "http://192.0.2.20:18700",
        f"{ENV_PREFIX}_{name}": value,
    }
    with pytest.raises(ConfigError, match=name):
        load_config(env)
