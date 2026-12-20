"""The single validated configuration object for the TiKV nodestore backend.

Every option is resolved once, at backend construction: an explicit
``SENTRY_NODESTORE_OPTIONS`` entry wins, a ``SENTRY_NODESTORE_TIKV_*``
environment variable is the fallback, and nothing re-reads the environment
afterwards. Invalid values are rejected with actionable errors instead of
failing at first use.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from os import PathLike
from typing import Any

from sentry_tikv_nodestore.exceptions import TiKVError
from sentry_tikv_nodestore.raw_client import (
    DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE,
    DEFAULT_TIMEOUT_SECONDS,
    validate_config,
)

_ENV_PREFIX = "SENTRY_NODESTORE_TIKV_"

#: Namespace prepended to every node ID (see GLOSSARY: Key Prefix). It groups
#: all nodestore keys contiguously so future cleanup commands can scan the
#: prefix, and isolates this backend from other RawKV users of the cluster.
DEFAULT_KEY_PREFIX = b"sentry:"

_VALID_OPTIONS = frozenset(
    {
        "pd_endpoints",
        "timeout",
        "grpc_max_decoding_message_size",
        "ca_path",
        "cert_path",
        "key_path",
        "keyspace",
        "key_prefix",
        "default_ttl",
    }
)


@dataclass(frozen=True)
class TiKVConfig:
    """Validated settings for :class:`TiKVNodeStorage`, read once at construction.

    Attributes:
        pd_endpoints: PD ``host:port`` endpoints of the TiKV cluster.
        timeout: Request timeout in seconds.
        grpc_max_decoding_message_size: gRPC decoding limit in bytes.
        ca_path: mTLS CA file path; set only together with cert and key.
        cert_path: mTLS certificate file path.
        key_path: mTLS key file path.
        keyspace: TiKV API v2 keyspace, or `None` for the default one.
        key_prefix: Byte namespace prepended to every node ID.
        default_ttl_secs: Retention applied to every write, in whole seconds,
            or `None` to store without expiry.
    """

    pd_endpoints: tuple[str, ...]
    timeout: float
    grpc_max_decoding_message_size: int
    ca_path: str | None
    cert_path: str | None
    key_path: str | None
    keyspace: str | None
    key_prefix: bytes
    default_ttl_secs: int | None

    @classmethod
    def from_options(cls, options: Mapping[str, Any] | None = None) -> TiKVConfig:
        """Resolve and validate the backend options.

        Args:
            options: The ``SENTRY_NODESTORE_OPTIONS`` mapping; every explicit
                entry wins over the matching ``SENTRY_NODESTORE_TIKV_*``
                environment variable.

        Raises:
            TiKVError: an option is unknown or has an invalid value.
        """
        options = options or {}
        unknown = set(options) - _VALID_OPTIONS
        if unknown:
            raise TiKVError(
                f"unknown TiKVNodeStorage option(s): {', '.join(sorted(unknown))}; "
                f"valid options: {', '.join(sorted(_VALID_OPTIONS))}"
            )

        pd_endpoints = _pd_endpoints(options)
        timeout = _number(options, "timeout", DEFAULT_TIMEOUT_SECONDS)
        grpc_max_decoding_message_size = _integer(
            options, "grpc_max_decoding_message_size", DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE
        )
        ca_path = _path(options, "ca_path")
        cert_path = _path(options, "cert_path")
        key_path = _path(options, "key_path")
        keyspace = _text(options, "keyspace")

        # The connection options get the same native validation the client
        # applies on connect, so an invalid value fails here, at construction.
        validate_config(
            list(pd_endpoints),
            timeout=timeout,
            grpc_max_decoding_message_size=grpc_max_decoding_message_size,
            ca_path=ca_path,
            cert_path=cert_path,
            key_path=key_path,
            keyspace=keyspace,
        )

        return cls(
            pd_endpoints=tuple(pd_endpoints),
            timeout=timeout,
            grpc_max_decoding_message_size=grpc_max_decoding_message_size,
            ca_path=ca_path,
            cert_path=cert_path,
            key_path=key_path,
            keyspace=keyspace,
            key_prefix=_key_prefix(options),
            default_ttl_secs=_default_ttl(options),
        )


def _raw_option(name: str, options: Mapping[str, Any]) -> Any:
    """Explicit option first, then the ``SENTRY_NODESTORE_TIKV_*`` variable."""
    value = options.get(name)
    if value is None:
        value = os.getenv(_ENV_PREFIX + name.upper())
    return value


def _pd_endpoints(options: Mapping[str, Any]) -> list[str]:
    raw = options.get("pd_endpoints")
    if raw is not None:
        # An explicit option must be a sequence; a bare string is a config error
        # (the environment variable below is the only string form accepted).
        if isinstance(raw, (str, bytes)):
            raise TiKVError(
                "pd_endpoints must be a sequence of host:port strings, not a single string"
            )
        if not isinstance(raw, Sequence):
            raise TiKVError(
                f"pd_endpoints must be a sequence of host:port strings, got {type(raw).__name__}"
            )
        endpoints = [str(endpoint) for endpoint in raw]
    else:
        env = os.getenv(_ENV_PREFIX + "PD_ENDPOINTS")
        if env is None or not env.strip():
            raise TiKVError(
                "pd_endpoints is required: set it in SENTRY_NODESTORE_OPTIONS or as the "
                "comma-separated SENTRY_NODESTORE_TIKV_PD_ENDPOINTS environment variable"
            )
        endpoints = [endpoint.strip() for endpoint in env.split(",")]
    if not endpoints or any(not endpoint for endpoint in endpoints):
        raise TiKVError("pd_endpoints must contain at least one non-empty host:port string")
    return endpoints


def _number(options: Mapping[str, Any], name: str, default: float) -> float:
    raw = _raw_option(name, options)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        raise TiKVError(f"{name} must be a number, got {raw!r}") from None


def _integer(options: Mapping[str, Any], name: str, default: int) -> int:
    raw = _raw_option(name, options)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise TiKVError(f"{name} must be an integer, got {raw!r}") from None


def _path(options: Mapping[str, Any], name: str) -> str | None:
    raw = _raw_option(name, options)
    if raw is None or raw == "":
        return None
    if isinstance(raw, (str, PathLike)):
        return os.fspath(raw)
    raise TiKVError(f"{name} must be a filesystem path, got {type(raw).__name__}")


def _text(options: Mapping[str, Any], name: str) -> str | None:
    raw = _raw_option(name, options)
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        return raw
    raise TiKVError(f"{name} must be a string, got {type(raw).__name__}")


def _key_prefix(options: Mapping[str, Any]) -> bytes:
    raw = _raw_option("key_prefix", options)
    if raw is None or raw == "":
        return DEFAULT_KEY_PREFIX
    if isinstance(raw, str):
        return raw.encode()
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw)
    raise TiKVError(f"key_prefix must be str or bytes, got {type(raw).__name__}")


def _default_ttl(options: Mapping[str, Any]) -> int | None:
    raw = _raw_option("default_ttl", options)
    if raw is None or raw == "":
        return None
    if isinstance(raw, timedelta):
        seconds = raw.total_seconds()
    elif isinstance(raw, bool):
        raise TiKVError(f"default_ttl must be a timedelta or whole seconds, got {raw!r}")
    elif isinstance(raw, (int, float, str)):
        try:
            seconds = float(raw)
        except ValueError:
            raise TiKVError(
                "default_ttl must be a datetime.timedelta or a number of whole seconds, "
                f"got {raw!r}"
            ) from None
    else:
        raise TiKVError(
            f"default_ttl must be a datetime.timedelta or a number of whole seconds, got {raw!r}"
        )
    if seconds <= 0 or seconds != int(seconds):
        raise TiKVError(f"default_ttl must be a positive whole number of seconds, got {raw!r}")
    return int(seconds)
