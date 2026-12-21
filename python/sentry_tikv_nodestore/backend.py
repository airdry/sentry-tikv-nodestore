"""Sentry NodeStorage backend persisting nodes in TiKV RawKV.

Keys are flat, ``<key_prefix><node_id>`` (ADR-0002): one key per node, no
date buckets, so point reads never probe multiple ranges. Retention is
TiKV's native RawKV TTL — ``default_ttl`` for every write plus an optional
per-write override — which makes :meth:`TiKVNodeStorage.cleanup` a no-op.
Payloads are compressed by the native zstd codec with a 1-byte format
header and a safe Raft size guard before they reach TiKV.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, Protocol

from sentry_sdk import traces

import sentry_tikv_nodestore._native as _native
import sentry_tikv_nodestore.telemetry as telemetry
from sentry_tikv_nodestore.config import TiKVConfig
from sentry_tikv_nodestore.exceptions import TiKVError, TiKVTimeoutError
from sentry_tikv_nodestore.raw_client import RawClient

try:
    from sentry.services.nodestore.base import NodeStorage
except ImportError:
    from sentry.nodestore.base import NodeStorage


class RawKVClient(Protocol):
    """The synchronous RawKV surface the backend depends on.

    ``RawClient`` satisfies it structurally; test doubles only need these
    six operations.
    """

    def get(self, key: bytes) -> bytes | None:
        """Return the value stored under `key`, or `None` when it is absent."""
        ...

    def batch_get(self, keys: Sequence[bytes]) -> dict[bytes, bytes]:
        """Return the values of `keys` that exist, keyed by key."""
        ...

    def put(self, key: bytes, value: bytes) -> None:
        """Store `value` under `key`, replacing any previous value."""
        ...

    def put_with_ttl(self, key: bytes, value: bytes, ttl_secs: int) -> None:
        """Store `value` under `key`, expiring it after `ttl_secs` seconds."""
        ...

    def delete(self, key: bytes) -> None:
        """Remove `key`; deleting an absent key is a no-op."""
        ...

    def batch_delete(self, keys: Sequence[bytes]) -> None:
        """Remove every key in `keys`; absent keys are ignored."""
        ...


class TiKVNodeStorage(NodeStorage):
    """A Sentry NodeStorage implementation backed by TiKV RawKV.

    Options come from ``SENTRY_NODESTORE_OPTIONS`` with
    ``SENTRY_NODESTORE_TIKV_*`` environment fallbacks, validated once at
    construction by :class:`TiKVConfig`:

      - ``pd_endpoints`` (required): PD ``host:port`` endpoints.
      - ``timeout`` (default: 10 seconds): request timeout.
      - ``grpc_max_decoding_message_size`` (default: 32 MiB).
      - ``ca_path`` / ``cert_path`` / ``key_path``: mTLS, all three or none.
      - ``keyspace``: TiKV API v2 keyspace.
      - ``key_prefix`` (default: ``b"sentry:"``): flat-key namespace.
      - ``default_ttl``: retention in whole seconds (or a ``timedelta``)
        applied to every write; requires a TTL-enabled TiKV cluster.

    TiKV errors propagate fail-fast: no read or write is silently dropped,
    and a `None` result only ever means the Node ID is absent.
    """

    logger = logging.getLogger("sentry.nodestore.tikv")

    def __init__(self, client: RawKVClient | None = None, **options: Any) -> None:
        """Construct the backend.

        Args:
            client: An already connected client; when omitted, one is
                connected from the validated configuration. Tests inject a
                double here.
            **options: ``SENTRY_NODESTORE_OPTIONS`` entries.

        Raises:
            TiKVError: the options are invalid, or connecting failed.
        """
        self.config = TiKVConfig.from_options(options)
        self.client = client if client is not None else self._connect()
        super().__init__()

    def _connect(self) -> RawClient:
        """Connect a client from the validated configuration."""
        config = self.config
        return RawClient.connect(
            config.pd_endpoints,
            timeout=config.timeout,
            grpc_max_decoding_message_size=config.grpc_max_decoding_message_size,
            ca_path=config.ca_path,
            cert_path=config.cert_path,
            key_path=config.key_path,
            keyspace=config.keyspace,
        )

    def _key(self, id: str) -> bytes:
        """Build the flat TiKV key ``<key_prefix><node_id>``."""
        return self.config.key_prefix + id.encode("utf-8")

    def _probe_key(self) -> bytes:
        """A key that can never collide with a node: node IDs are ASCII."""
        return self.config.key_prefix + b"\x00bootstrap-probe"

    def _ttl_secs(self, ttl: timedelta | None) -> int | None:
        """Resolve the effective TTL: the per-write `ttl` wins over `default_ttl`."""
        if ttl is None:
            return self.config.default_ttl_secs
        seconds = ttl.total_seconds()
        if seconds <= 0 or seconds != int(seconds):
            raise TiKVError(f"ttl must be a positive whole number of seconds, got {ttl!r}")
        return int(seconds)

    # --- NodeStorage byte-level contract ---------------------------------

    def _record_error(self, operation: str, error: TiKVError) -> None:
        """Count a failed storage operation in ``nodestore.tikv.*`` counters."""
        telemetry.sentry_incr(
            "nodestore.tikv.error", tags={"operation": operation, "type": type(error).__name__}
        )
        if isinstance(error, TiKVTimeoutError):
            telemetry.sentry_incr("nodestore.tikv.timeout", tags={"operation": operation})

    @traces.trace
    def _get_bytes(self, id: str) -> bytes | None:
        """Fetch the stored payload of `id`, or `None` when it is absent.

        Like Sentry's built-in Bigtable backend, the latency metric encapsulates
        the decompression, and both the compressed and the uncompressed size are
        reported.
        """
        with telemetry.otel_span("nodestore.get", key_count=1) as span:
            try:
                with telemetry.measure_storage_operation("get", "nodestore") as emitter:
                    stored = self.client.get(self._key(id))
                    if stored is None:
                        return None
                    emitter.record_compressed_size(len(stored), telemetry.BACKEND_COMPRESSION)
                    payload = _native.decompress_payload(stored)
                    emitter.record_uncompressed_size(len(payload))
                    span.set_attribute("tikv.payload_bytes", len(payload))
                    return payload
            except TiKVError as error:
                self._record_error("get", error)
                raise

    @traces.trace
    def _get_bytes_multi(self, id_list: list[str]) -> dict[str, bytes | None]:
        """Fetch payloads in one batched round-trip; absent IDs map to `None`.

        Like Sentry's built-in Bigtable backend, the latency metric encapsulates
        the decompression performed for the batch.
        """
        if not id_list:
            return {}
        keys = {self._key(id): id for id in id_list}
        with telemetry.otel_span("nodestore.get_multi", key_count=len(keys)) as span:
            try:
                with telemetry.measure_storage_operation("get-multi", "nodestore"):
                    found = self.client.batch_get(list(keys))
                    payloads = {
                        key: _native.decompress_payload(value) for key, value in found.items()
                    }
            except TiKVError as error:
                self._record_error("get_multi", error)
                raise
            span.set_attribute("tikv.payload_bytes", sum(map(len, payloads.values())))
            return {id: payloads.get(key) for key, id in keys.items()}

    def _set_bytes(self, id: str, data: bytes, ttl: timedelta | None = None) -> None:
        """Compress `data` and store it under `id`, expiring per the effective TTL.

        Like Sentry's built-in Bigtable backend, the latency metric encapsulates
        the compression, and both the compressed and the uncompressed size are
        reported.
        """
        key = self._key(id)
        ttl_secs = self._ttl_secs(ttl)
        with telemetry.otel_span("nodestore.set", key_count=1, payload_bytes=len(data)):
            try:
                with telemetry.measure_storage_operation("put", "nodestore") as emitter:
                    stored = _native.compress_payload(data)
                    emitter.record_uncompressed_size(len(data))
                    emitter.record_compressed_size(len(stored), telemetry.BACKEND_COMPRESSION)
                    if ttl_secs is None:
                        self.client.put(key, stored)
                    else:
                        self.client.put_with_ttl(key, stored, ttl_secs)
            except TiKVError as error:
                self._record_error("set", error)
                raise

    # --- NodeStorage public API -------------------------------------------

    def delete(self, id: str) -> None:
        """Delete the node `id`; deleting an absent node is a no-op."""
        with (
            traces.start_span(
                name="nodestore.tikv.delete",
                attributes={"sentry.op": "nodestore.tikv.delete"},
            ),
            telemetry.otel_span("nodestore.delete", key_count=1),
        ):
            try:
                with telemetry.measure_storage_operation("delete", "nodestore"):
                    self.client.delete(self._key(id))
            except TiKVError as error:
                self._record_error("delete", error)
                raise

    def delete_multi(self, id_list: list[str]) -> None:
        """Delete every node in one batched round-trip."""
        if not id_list:
            return
        keys = [self._key(id) for id in id_list]
        with (
            traces.start_span(
                name="nodestore.tikv.delete_multi",
                attributes={
                    "sentry.op": "nodestore.tikv.delete_multi",
                    "num_ids": len(id_list),
                },
            ),
            telemetry.otel_span("nodestore.delete_multi", key_count=len(keys)),
        ):
            try:
                with telemetry.measure_storage_operation("delete-multi", "nodestore"):
                    self.client.batch_delete(keys)
            except TiKVError as error:
                self._record_error("delete_multi", error)
                raise

    def cleanup(self, cutoff_timestamp: datetime) -> None:
        """No-op: retention is enforced by native RawKV TTL (ADR-0002)."""
        self.logger.debug(
            "cleanup.skipped",
            extra={"reason": "native TTL", "cutoff_timestamp": cutoff_timestamp},
        )

    def validate(self) -> None:
        """Verify the cluster is reachable and answers for the configured keyspace.

        Raises the underlying `TiKVError` when the round-trip fails.
        """
        self.client.get(self._probe_key())
        self.logger.debug("validate.ok", extra={"pd_endpoints": self.config.pd_endpoints})

    def bootstrap(self) -> None:
        """Probe the write path end to end, including TTL when configured.

        Raises:
            TiKVError: the cluster is unreachable, or `default_ttl` is
                configured but the cluster rejects TTL writes (it must run
                with `storage.enable-ttl = true` on API v1, or with API v2
                TTL enabled).
        """
        probe = self._probe_key()
        ttl_secs = self.config.default_ttl_secs
        try:
            if ttl_secs is None:
                self.client.put(probe, b"")
                self.client.get(probe)
            else:
                self.client.put_with_ttl(probe, b"", ttl_secs)
                if self.client.get(probe) is None:
                    raise TiKVError("the TTL probe write was not readable back")
        except TiKVError as err:
            if ttl_secs is not None:
                raise TiKVError(
                    "bootstrap failed: default_ttl is configured, so the TiKV cluster must "
                    "run with storage.enable-ttl = true (API v1) or API v2 TTL enabled; "
                    f"the TTL probe write failed with: {err}"
                ) from err
            raise
        self.client.delete(probe)
        self.logger.info("bootstrap.probe.ok", extra={"ttl_secs": ttl_secs})
