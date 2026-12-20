"""Offline unit tests for TiKVConfig option resolution and validation."""

from datetime import timedelta

import pytest

from sentry_tikv_nodestore.config import DEFAULT_KEY_PREFIX, TiKVConfig
from sentry_tikv_nodestore.exceptions import TiKVError
from sentry_tikv_nodestore.raw_client import (
    DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE,
    DEFAULT_TIMEOUT_SECONDS,
)

PD_ENDPOINTS = ["127.0.0.1:2379"]


def test_defaults_are_applied() -> None:
    config = TiKVConfig.from_options({"pd_endpoints": PD_ENDPOINTS})

    assert config.pd_endpoints == ("127.0.0.1:2379",)
    assert config.timeout == DEFAULT_TIMEOUT_SECONDS
    assert config.grpc_max_decoding_message_size == DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE
    assert config.ca_path is None
    assert config.cert_path is None
    assert config.key_path is None
    assert config.keyspace is None
    assert config.key_prefix == DEFAULT_KEY_PREFIX == b"sentry:"
    assert config.default_ttl_secs is None


def test_options_win_over_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SENTRY_NODESTORE_TIKV_PD_ENDPOINTS", "10.0.0.1:2379")
    monkeypatch.setenv("SENTRY_NODESTORE_TIKV_TIMEOUT", "99")

    config = TiKVConfig.from_options({"pd_endpoints": PD_ENDPOINTS, "timeout": 2.5})

    assert config.pd_endpoints == ("127.0.0.1:2379",)
    assert config.timeout == 2.5


def test_environment_variables_are_the_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SENTRY_NODESTORE_TIKV_PD_ENDPOINTS", "10.0.0.1:2379,10.0.0.2:2379")
    monkeypatch.setenv("SENTRY_NODESTORE_TIKV_TIMEOUT", "2.5")
    monkeypatch.setenv("SENTRY_NODESTORE_TIKV_GRPC_MAX_DECODING_MESSAGE_SIZE", "1024")
    monkeypatch.setenv("SENTRY_NODESTORE_TIKV_KEYSPACE", "KEYSPACE")
    monkeypatch.setenv("SENTRY_NODESTORE_TIKV_KEY_PREFIX", "pfx:")
    monkeypatch.setenv("SENTRY_NODESTORE_TIKV_DEFAULT_TTL", "300")

    config = TiKVConfig.from_options()

    assert config.pd_endpoints == ("10.0.0.1:2379", "10.0.0.2:2379")
    assert config.timeout == 2.5
    assert config.grpc_max_decoding_message_size == 1024
    assert config.keyspace == "KEYSPACE"
    assert config.key_prefix == b"pfx:"
    assert config.default_ttl_secs == 300


def test_missing_pd_endpoints_is_actionable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SENTRY_NODESTORE_TIKV_PD_ENDPOINTS", raising=False)

    with pytest.raises(TiKVError) as excinfo:
        TiKVConfig.from_options()

    message = str(excinfo.value)
    assert "pd_endpoints is required" in message
    assert "SENTRY_NODESTORE_OPTIONS" in message
    assert "SENTRY_NODESTORE_TIKV_PD_ENDPOINTS" in message


def test_pd_endpoints_as_a_bare_string_is_rejected() -> None:
    with pytest.raises(TiKVError, match="sequence of host:port"):
        TiKVConfig.from_options({"pd_endpoints": "127.0.0.1:2379"})


def test_empty_pd_endpoint_is_rejected() -> None:
    with pytest.raises(TiKVError, match="non-empty host:port"):
        TiKVConfig.from_options({"pd_endpoints": ["127.0.0.1:2379", ""]})


def test_malformed_pd_endpoints_are_rejected() -> None:
    with pytest.raises(TiKVError, match="host:port pair"):
        TiKVConfig.from_options({"pd_endpoints": ["no-port"]})


def test_invalid_timeout_is_rejected() -> None:
    with pytest.raises(TiKVError, match="timeout must be a number"):
        TiKVConfig.from_options({"pd_endpoints": PD_ENDPOINTS, "timeout": "soon"})


def test_non_positive_timeout_is_rejected() -> None:
    with pytest.raises(TiKVError, match="positive number of seconds"):
        TiKVConfig.from_options({"pd_endpoints": PD_ENDPOINTS, "timeout": 0})


def test_invalid_grpc_message_size_is_rejected() -> None:
    with pytest.raises(TiKVError, match="grpc_max_decoding_message_size must be an integer"):
        TiKVConfig.from_options(
            {"pd_endpoints": PD_ENDPOINTS, "grpc_max_decoding_message_size": "big"}
        )


def test_partial_mtls_is_rejected() -> None:
    with pytest.raises(TiKVError, match="mTLS requires ca_path, cert_path and key_path"):
        TiKVConfig.from_options({"pd_endpoints": PD_ENDPOINTS, "ca_path": "ca.pem"})


def test_key_prefix_accepts_str_and_bytes() -> None:
    from_str = TiKVConfig.from_options({"pd_endpoints": PD_ENDPOINTS, "key_prefix": "pfx:"})
    from_bytes = TiKVConfig.from_options({"pd_endpoints": PD_ENDPOINTS, "key_prefix": b"\x00pfx"})

    assert from_str.key_prefix == b"pfx:"
    assert from_bytes.key_prefix == b"\x00pfx"


def test_empty_bytes_key_prefix_is_honoured() -> None:
    config = TiKVConfig.from_options({"pd_endpoints": PD_ENDPOINTS, "key_prefix": b""})

    assert config.key_prefix == b""


def test_invalid_key_prefix_is_rejected() -> None:
    with pytest.raises(TiKVError, match="key_prefix must be str or bytes"):
        TiKVConfig.from_options({"pd_endpoints": PD_ENDPOINTS, "key_prefix": 42})


@pytest.mark.parametrize(
    "value",
    [300, timedelta(minutes=5), timedelta(seconds=300)],
    ids=["int-seconds", "timedelta-minutes", "timedelta-seconds"],
)
def test_default_ttl_accepts_whole_seconds(value: int | timedelta) -> None:
    config = TiKVConfig.from_options({"pd_endpoints": PD_ENDPOINTS, "default_ttl": value})

    assert config.default_ttl_secs == 300


@pytest.mark.parametrize(
    "value",
    [0, -300, timedelta(seconds=0), timedelta(milliseconds=500), "abc", True],
    ids=["zero", "negative", "zero-timedelta", "fractional", "non-numeric", "bool"],
)
def test_invalid_default_ttl_is_rejected(value: object) -> None:
    with pytest.raises(TiKVError, match="default_ttl"):
        TiKVConfig.from_options({"pd_endpoints": PD_ENDPOINTS, "default_ttl": value})


def test_unknown_option_is_rejected_with_the_valid_names() -> None:
    with pytest.raises(TiKVError) as excinfo:
        TiKVConfig.from_options({"pd_endpoints": PD_ENDPOINTS, "timout": 5})

    message = str(excinfo.value)
    assert "unknown TiKVNodeStorage option(s): timout" in message
    assert "pd_endpoints" in message
    assert "default_ttl" in message


def test_config_is_frozen_after_construction() -> None:
    config = TiKVConfig.from_options({"pd_endpoints": PD_ENDPOINTS})

    with pytest.raises(AttributeError):
        config.timeout = 5  # ty: ignore[invalid-assignment]
