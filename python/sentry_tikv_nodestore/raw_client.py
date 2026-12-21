"""Thin synchronous wrapper over the native TiKV RawKV client.

Every storage operation emits an OpenTelemetry client span while
``opentelemetry-api`` is importable (see :mod:`sentry_tikv_nodestore.telemetry`):
``db.system="tikv"``, the operation name, the number of keys touched, and the
stored payload byte sizes. Without ``opentelemetry-api`` the spans — and any
overhead beyond one ``None`` check — disappear.
"""

from __future__ import annotations

from collections.abc import Sequence
from os import PathLike

# Import the extension submodule directly, not through the package root: the
# root package imports `exceptions`, and the layering contract only allows the
# raw client to depend on `exceptions` and `_native` directly.
import sentry_tikv_nodestore._native as _native
import sentry_tikv_nodestore.telemetry as telemetry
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
        with telemetry.otel_span("get", key_count=1) as span:
            value = self._native.get(key)
            if value is not None:
                span.set_attribute("tikv.payload_bytes", len(value))
            return value

    def put(self, key: bytes, value: bytes) -> None:
        """Store `value` under `key`, replacing any previous value."""
        with telemetry.otel_span("put", key_count=1, payload_bytes=len(value)):
            self._native.put(key, value)

    def put_with_ttl(self, key: bytes, value: bytes, ttl_secs: int) -> None:
        """Store `value` under `key`, expiring it after `ttl_secs` seconds."""
        with telemetry.otel_span("put_with_ttl", key_count=1, payload_bytes=len(value)) as span:
            span.set_attribute("tikv.ttl_secs", ttl_secs)
            self._native.put_with_ttl(key, value, ttl_secs)

    def get_key_ttl_secs(self, key: bytes) -> int | None:
        """Return the remaining lifetime of `key` in seconds, or `None` when it is absent."""
        with telemetry.otel_span("get_key_ttl_secs", key_count=1) as span:
            ttl = self._native.get_key_ttl_secs(key)
            if ttl is not None:
                span.set_attribute("tikv.ttl_secs", ttl)
            return ttl

    def batch_get(self, keys: Sequence[bytes]) -> dict[bytes, bytes]:
        """Return the values of `keys` that exist, keyed by key; absent keys are omitted."""
        keys = list(keys)
        with telemetry.otel_span("batch_get", key_count=len(keys)) as span:
            found = self._native.batch_get(keys)
            span.set_attribute("tikv.payload_bytes", sum(len(value) for value in found.values()))
            return found

    def batch_put(self, pairs: Sequence[tuple[bytes, bytes]]) -> None:
        """Store every `(key, value)` pair, replacing any previous values."""
        pairs = list(pairs)
        size = sum(len(value) for _key, value in pairs)
        with telemetry.otel_span("batch_put", key_count=len(pairs), payload_bytes=size):
            self._native.batch_put(pairs)

    def batch_put_with_ttl(self, pairs: Sequence[tuple[bytes, bytes]], ttl_secs: int) -> None:
        """Store every `(key, value)` pair with the same expiry of `ttl_secs` seconds."""
        pairs = list(pairs)
        size = sum(len(value) for _key, value in pairs)
        with telemetry.otel_span(
            "batch_put_with_ttl", key_count=len(pairs), payload_bytes=size
        ) as span:
            span.set_attribute("tikv.ttl_secs", ttl_secs)
            self._native.batch_put_with_ttl(pairs, ttl_secs)

    def batch_delete(self, keys: Sequence[bytes]) -> None:
        """Remove every key in `keys`; absent keys are ignored."""
        keys = list(keys)
        with telemetry.otel_span("batch_delete", key_count=len(keys)):
            self._native.batch_delete(keys)

    def delete_range(
        self,
        start: bytes | None,
        end: bytes | None,
        *,
        include_start: bool = True,
        include_end: bool = False,
    ) -> None:
        """Remove every key in `[start, end)`; `None` leaves that side unbounded."""
        with telemetry.otel_span("delete_range"):
            self._native.delete_range(
                start, end, include_start=include_start, include_end=include_end
            )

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
        with telemetry.otel_span("scan") as span:
            span.set_attribute("tikv.limit", limit)
            pairs = self._native.scan(
                start,
                end,
                include_start=include_start,
                include_end=include_end,
                reverse=reverse,
                limit=limit,
            )
            span.set_attribute("tikv.key_count", len(pairs))
            span.set_attribute("tikv.payload_bytes", sum(len(value) for _key, value in pairs))
            return pairs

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
        with telemetry.otel_span("scan_keys") as span:
            span.set_attribute("tikv.limit", limit)
            keys = self._native.scan_keys(
                start,
                end,
                include_start=include_start,
                include_end=include_end,
                reverse=reverse,
                limit=limit,
            )
            span.set_attribute("tikv.key_count", len(keys))
            return keys

    def with_cf(self, cf: str) -> RawClient:
        """Return a client bound to column family `cf` (`default`, `write` or `lock`)."""
        return RawClient(self._native.with_cf(cf))

    def delete(self, key: bytes) -> None:
        """Remove `key`; deleting an absent key is a no-op."""
        with telemetry.otel_span("delete", key_count=1):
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
