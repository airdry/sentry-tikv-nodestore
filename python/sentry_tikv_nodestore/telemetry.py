"""Observability plumbing shared by the raw client and the nodestore backend.

Two independent telemetry channels live here, and both are strictly optional
at runtime — the package keeps zero mandatory dependencies beyond the Sentry
host application it is loaded into:

  - ``otel_span``: OpenTelemetry client spans, emitted while
    ``opentelemetry-api`` is importable and silently skipped when it is not.
  - ``measure_storage_operation`` / ``sentry_incr``: Sentry storage metrics.
    ``measure_storage_operation`` prefers the host application's own helper
    from ``sentry.objectstore.metrics`` (Sentry 25.x/26.x) and, on hosts
    where that module does not exist yet (Sentry 24.x), falls back to an
    emitter that reproduces the same metric names, tags, and units on top of
    ``sentry.utils.metrics``. When no Sentry is present at all (a bare
    ``RawClient`` used outside Sentry), both degrade to no-ops.
"""

from __future__ import annotations

import time
from collections.abc import Generator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from opentelemetry.trace import Span, Tracer

DB_SYSTEM = "tikv"
"""Value of the OpenTelemetry ``db.system`` attribute used by every span."""

BACKEND_COMPRESSION = "zstd"
"""Compression tag reported to Sentry storage metrics (ADR-0002: native zstd codec)."""

try:  # opentelemetry-api is an optional install, never a dependency.
    from opentelemetry import trace as _otel_trace
    from opentelemetry.trace import SpanKind

    tracer: Tracer | None = _otel_trace.get_tracer("sentry_tikv_nodestore")
    _CLIENT_SPAN_KIND = SpanKind.CLIENT
except ImportError:
    tracer = None
    _CLIENT_SPAN_KIND = None


class SpanLike(Protocol):
    """The slice of the OpenTelemetry ``Span`` API the callers rely on."""

    def set_attribute(self, key: str, value: object) -> None:
        """Set a single attribute on the span."""
        ...


class StorageMetricEmitterLike(Protocol):
    """The emitter surface ``measure_storage_operation`` yields."""

    def record_uncompressed_size(self, value: int) -> None:
        """Record the payload size before compression."""
        ...

    def record_compressed_size(self, value: int, compression: str = "unknown") -> None:
        """Record the payload size after compression."""


class _NullSpan:
    """Stand-in for an OpenTelemetry span when OpenTelemetry is absent."""

    __slots__ = ()

    def set_attribute(self, key: str, value: object) -> None:
        """No-op: there is no span to set an attribute on."""


class _NullStorageMetricEmitter:
    """Stand-in for Sentry's emitter on hosts without Sentry metrics."""

    __slots__ = ()

    def record_uncompressed_size(self, value: int) -> None:
        """No-op: there is no metrics backend to record on."""

    def record_compressed_size(self, value: int, compression: str = "unknown") -> None:
        """No-op: there is no metrics backend to record on."""


class _FallbackStorageMetricEmitter:
    """Sentry 24.x fallback reproducing Sentry 25.x/26.x storage metrics.

    Emits the same ``storage.<operation>.*`` series, tags, and units as
    ``sentry.objectstore.metrics.StorageMetricEmitter``, driven by
    ``sentry.utils.metrics`` which exists on every Sentry host.
    """

    __slots__ = (
        "_metrics",
        "compressed_size",
        "compression",
        "operation",
        "uncompressed_size",
        "usecase",
    )

    def __init__(self, operation: str, usecase: str, metrics: Any) -> None:
        self.operation = operation
        self.usecase = usecase
        self._metrics = metrics
        self.uncompressed_size: int | None = None
        self.compressed_size: int | None = None
        self.compression = "unknown"

    def record_uncompressed_size(self, value: int) -> None:
        """Emit the pre-compression size with ``compression="none"``."""
        self._metrics.distribution(
            f"storage.{self.operation}.size", value, tags=self._tags("none"), unit="byte"
        )
        self.uncompressed_size = value

    def record_compressed_size(self, value: int, compression: str = "unknown") -> None:
        """Emit the post-compression size with the codec as its tag."""
        self._metrics.distribution(
            f"storage.{self.operation}.size", value, tags=self._tags(compression), unit="byte"
        )
        self.compressed_size = value
        self.compression = compression

    def maybe_record_compression_ratio(self) -> None:
        """Emit ``compressed / uncompressed`` once both sizes are known."""
        if not self.uncompressed_size or not self.compressed_size:
            return
        value = self.compressed_size / self.uncompressed_size
        self._metrics.distribution(
            f"storage.{self.operation}.compression_ratio", value, tags=self._tags(self.compression)
        )

    def maybe_record_throughputs(self, elapsed: float) -> None:
        """Emit ``size / elapsed`` and ``elapsed / size`` per recorded size."""
        if elapsed <= 0:
            return
        sizes: list[tuple[int, str]] = []
        if self.uncompressed_size:
            sizes.append((self.uncompressed_size, "none"))
        if self.compressed_size:
            sizes.append((self.compressed_size, self.compression))
        for size, compression in sizes:
            tags = self._tags(compression)
            self._metrics.distribution(
                f"storage.{self.operation}.throughput", size / elapsed, tags=tags
            )
            self._metrics.distribution(
                f"storage.{self.operation}.inverse_throughput", elapsed / size, tags=tags
            )

    def _tags(self, compression: str) -> dict[str, str]:
        return {"usecase": self.usecase, "compression": compression}


@contextmanager
def otel_span(
    operation: str,
    *,
    key_count: int | None = None,
    payload_bytes: int | None = None,
) -> Generator[Span | _NullSpan, None, None]:
    """Open a client span ``tikv.<operation>`` while OpenTelemetry is available.

    Args:
        operation: Value of the ``db.operation`` attribute and the span-name
            suffix (``tikv.<operation>``).
        key_count: Number of keys the operation touches, if known upfront.
        payload_bytes: Total payload size of the operation, if known upfront;
            sizes that only become known during the operation are set on the
            yielded span via ``set_attribute``.

    Yields:
        The started span, or a no-op stand-in when OpenTelemetry is absent.
    """
    if tracer is None or _CLIENT_SPAN_KIND is None:
        yield _NullSpan()
        return

    attributes: dict[str, str | int] = {"db.system": DB_SYSTEM, "db.operation": operation}
    if key_count is not None:
        attributes["tikv.key_count"] = key_count
    if payload_bytes is not None:
        attributes["tikv.payload_bytes"] = payload_bytes

    with tracer.start_as_current_span(
        f"tikv.{operation}", kind=_CLIENT_SPAN_KIND, attributes=attributes
    ) as span:
        yield span


@contextmanager
def measure_storage_operation(
    operation: str,
    usecase: str,
    uncompressed_size: int | None = None,
    compressed_size: int | None = None,
    compression: str = "unknown",
) -> Generator[StorageMetricEmitterLike, None, None]:
    """Record ``storage.<operation>.*`` metrics around a storage round-trip.

    Delegates to the host application's own
    ``sentry.objectstore.metrics.measure_storage_operation`` when it exists
    (Sentry 25.x/26.x); otherwise emits the same series through
    ``sentry.utils.metrics`` (Sentry 24.x); without Sentry it yields a no-op
    emitter so bare-``RawClient`` deployments run uninstrumented but
    unaffected.

    Yields:
        An emitter for sizes that only become known inside the block.
    """
    try:
        from sentry.objectstore.metrics import measure_storage_operation as host_measure
    except ImportError:
        pass
    else:
        with host_measure(
            operation, usecase, uncompressed_size, compressed_size, compression
        ) as emitter:
            yield emitter
        return

    try:
        from sentry.utils import metrics
    except ImportError:
        yield _NullStorageMetricEmitter()
        return

    emitter = _FallbackStorageMetricEmitter(operation, usecase, metrics)
    if uncompressed_size:
        emitter.record_uncompressed_size(uncompressed_size)
    if compressed_size:
        emitter.record_compressed_size(compressed_size, compression)

    start = time.monotonic()
    try:
        yield emitter
    finally:
        elapsed = time.monotonic() - start
        metrics.timing(f"storage.{operation}.latency", elapsed, tags={"usecase": usecase})
        emitter.maybe_record_compression_ratio()
        emitter.maybe_record_throughputs(elapsed)


def sentry_incr(name: str, tags: dict[str, str] | None = None) -> None:
    """Increment a Sentry counter; a no-op outside the Sentry host."""
    try:
        from sentry.utils import metrics
    except ImportError:
        return
    metrics.incr(name, tags=tags)
