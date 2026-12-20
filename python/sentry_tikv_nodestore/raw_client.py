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

    def put_with_ttl(self, key: bytes, value: bytes, ttl_secs: int) -> None:
        """Store `value` under `key`, expiring it after `ttl_secs` seconds."""
        self._native.put_with_ttl(key, value, ttl_secs)

    def get_key_ttl_secs(self, key: bytes) -> int | None:
        """Return the remaining lifetime of `key` in seconds, or `None` when it is absent."""
        return self._native.get_key_ttl_secs(key)

    def batch_get(self, keys: Sequence[bytes]) -> dict[bytes, bytes]:
        """Return the values of `keys` that exist, keyed by key; absent keys are omitted."""
        return self._native.batch_get(list(keys))

    def batch_put(self, pairs: Sequence[tuple[bytes, bytes]]) -> None:
        """Store every `(key, value)` pair, replacing any previous values."""
        self._native.batch_put(list(pairs))

    def batch_put_with_ttl(self, pairs: Sequence[tuple[bytes, bytes]], ttl_secs: int) -> None:
        """Store every `(key, value)` pair with the same expiry of `ttl_secs` seconds."""
        self._native.batch_put_with_ttl(list(pairs), ttl_secs)

    def batch_delete(self, keys: Sequence[bytes]) -> None:
        """Remove every key in `keys`; absent keys are ignored."""
        self._native.batch_delete(list(keys))

    def delete_range(
        self,
        start: bytes | None,
        end: bytes | None,
        *,
        include_start: bool = True,
        include_end: bool = False,
    ) -> None:
        """Remove every key in `[start, end)`; `None` leaves that side unbounded."""
        self._native.delete_range(start, end, include_start=include_start, include_end=include_end)

    def scan(
        self,
        start: bytes | None,
        end: bytes | None,
        *,
        include_start: bool = True,
        include_end: bool = False,
        reverse: bool = False,
        limit: int = 1024,
    ) -> list[tuple[bytes, bytes]]:
        """Return up to `limit` `(key, value)` pairs in `[start, end)`, ordered by key.

        A reverse scan needs an explicit `end`: TiKV cannot locate the tail of an
        open-ended range.
        """
        return self._native.scan(
            start,
            end,
            include_start=include_start,
            include_end=include_end,
            reverse=reverse,
            limit=limit,
        )

    def scan_keys(
        self,
        start: bytes | None,
        end: bytes | None,
        *,
        include_start: bool = True,
        include_end: bool = False,
        reverse: bool = False,
        limit: int = 1024,
    ) -> list[bytes]:
        """Return up to `limit` keys in `[start, end)`, ordered by key; values are not fetched."""
        return self._native.scan_keys(
            start,
            end,
            include_start=include_start,
            include_end=include_end,
            reverse=reverse,
            limit=limit,
        )

    def with_cf(self, cf: str) -> RawClient:
        """Return a client bound to column family `cf` (`default`, `write` or `lock`)."""
        return RawClient(self._native.with_cf(cf))

    def delete(self, key: bytes) -> None:
        """Remove `key`; deleting an absent key is a no-op."""
        self._native.delete(key)


def validate_config(
    pd_endpoints: Sequence[str],
    *,
    timeout: float | None = None,
    grpc_max_decoding_message_size: int | None = None,
    ca_path: str | PathLike[str] | None = None,
    cert_path: str | PathLike[str] | None = None,
    key_path: str | PathLike[str] | None = None,
    keyspace: str | None = None,
) -> None:
    """Validate connection options without connecting.

    Raises:
        TiKVError: the options are invalid.
    """
    if isinstance(pd_endpoints, (str, bytes)):
        raise TiKVError("PD endpoints must be a sequence of host:port strings, not a single string")
    _native.validate_config(
        list(pd_endpoints),
        timeout=timeout,
        grpc_max_decoding_message_size=grpc_max_decoding_message_size,
        ca_path=ca_path,
        cert_path=cert_path,
        key_path=key_path,
        keyspace=keyspace,
    )
