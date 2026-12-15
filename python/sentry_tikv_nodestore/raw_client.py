"""Thin synchronous wrapper over the native TiKV RawKV client."""

from __future__ import annotations

from collections.abc import Sequence
from os import PathLike

# Import the extension submodule directly, not through the package root: the
# root package imports `exceptions`, and the layering contract only allows the
# raw client to depend on `exceptions` and `_native` directly.
import sentry_tikv_nodestore._native as _native
from sentry_tikv_nodestore.exceptions import TiKVError

# Defined once in Rust (`src/config.rs`) and re-exported by the extension.
DEFAULT_TIMEOUT_SECONDS = _native.DEFAULT_TIMEOUT_SECONDS
DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE = _native.DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE


class RawClient:
    """Synchronous RawKV client.

    All network I/O runs in Rust on a shared Tokio runtime with the GIL released.
    """

    __slots__ = ("_native",)

    def __init__(self, native: _native.RawClient) -> None:
        """Wrap an already connected native client."""
        self._native = native

    @classmethod
    def connect(
        cls,
        pd_endpoints: Sequence[str],
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        grpc_max_decoding_message_size: int = DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE,
        ca_path: str | PathLike[str] | None = None,
        cert_path: str | PathLike[str] | None = None,
        key_path: str | PathLike[str] | None = None,
        keyspace: str | None = None,
    ) -> RawClient:
        """Connect to the TiKV cluster managed by `pd_endpoints`.

        Raises:
            TiKVError: invalid configuration.
            TiKVConnectionError: no PD endpoint could be reached.
            TiKVTimeoutError: connecting took longer than `timeout`.
        """
        if isinstance(pd_endpoints, (str, bytes)):
            raise TiKVError(
                "PD endpoints must be a sequence of host:port strings, not a single string"
            )
        return cls(
            _native.RawClient(
                list(pd_endpoints),
                timeout=timeout,
                grpc_max_decoding_message_size=grpc_max_decoding_message_size,
                ca_path=ca_path,
                cert_path=cert_path,
                key_path=key_path,
                keyspace=keyspace,
            )
        )

    def __repr__(self) -> str:
        """Mirror the native client, which lists the PD endpoints."""
        return repr(self._native)

    def get(self, key: bytes) -> bytes | None:
        """Return the value stored under `key`, or `None` when it is absent."""
        return self._native.get(key)

    def put(self, key: bytes, value: bytes) -> None:
        """Store `value` under `key`, replacing any previous value."""
        self._native.put(key, value)

    def delete(self, key: bytes) -> None:
        """Remove `key`; deleting an absent key is a no-op."""
        self._native.delete(key)
