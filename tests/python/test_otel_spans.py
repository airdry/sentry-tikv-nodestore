"""OpenTelemetry spans emitted by RawClient and TiKVNodeStorage.

Driven by a real ``opentelemetry-sdk`` in-memory tracer, so the span names,
``db.system``/``db.operation`` attributes, key counts, and payload byte sizes
are asserted against genuine SDK ``ReadableSpan`` objects. The last test
simulates an environment without OpenTelemetry and proves the operations run
clean anyway — the spans are strictly optional.
"""

import importlib
import sys
from collections.abc import Callable
from types import ModuleType
from typing import Any, cast

import pytest
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import sentry_tikv_nodestore._native as _native
import sentry_tikv_nodestore.telemetry as telemetry
from sentry_tikv_nodestore.backend import TiKVNodeStorage
from sentry_tikv_nodestore.raw_client import RawClient
from tests.fake_raw_client import FakeRawClient

PD_ENDPOINTS = ["127.0.0.1:2379"]
PAYLOAD = {"message": "hello otel"}


@pytest.fixture
def finished_spans(monkeypatch: pytest.MonkeyPatch) -> Callable[[], tuple[ReadableSpan, ...]]:
    """Swap in an in-memory SDK tracer and return a getter for the emitted spans."""
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(telemetry, "tracer", provider.get_tracer("tests"))
    return lambda: exporter.get_finished_spans()


def make_storage(client: Any = None) -> TiKVNodeStorage:
    return TiKVNodeStorage(
        client=client if client is not None else FakeRawClient(), pd_endpoints=PD_ENDPOINTS
    )


def test_raw_put_emits_span_with_key_count_and_stored_size(finished_spans) -> None:
    client = RawClient(cast("_native.RawClient", FakeRawClient()))

    client.put(b"key-1", b"value-1")

    span = finished_spans()[-1]
    assert span.name == "tikv.put"
    assert span.attributes == {
        "db.system": "tikv",
        "db.operation": "put",
        "tikv.key_count": 1,
        "tikv.payload_bytes": 7,
    }


def test_raw_get_emits_span_with_the_returned_size(finished_spans) -> None:
    client = RawClient(cast("_native.RawClient", FakeRawClient()))
    client.put(b"key-1", b"value-1")

    found = client.get(b"key-1")
    missing = client.get(b"absent")

    hit, miss = [s for s in finished_spans() if s.name == "tikv.get"]
    assert found == b"value-1"
    assert hit.attributes == {
        "db.system": "tikv",
        "db.operation": "get",
        "tikv.key_count": 1,
        "tikv.payload_bytes": 7,
    }
    assert missing is None
    assert miss.attributes == {
        "db.system": "tikv",
        "db.operation": "get",
        "tikv.key_count": 1,
    }


def test_raw_batch_get_records_key_count_and_the_sum_of_sizes(finished_spans) -> None:
    client = RawClient(cast("_native.RawClient", FakeRawClient()))
    client.put(b"key-1", b"value-1")
    client.put(b"key-2", b"value-222")

    assert client.batch_get([b"key-1", b"key-2", b"absent"]) == {
        b"key-1": b"value-1",
        b"key-2": b"value-222",
    }

    span = [s for s in finished_spans() if s.name == "tikv.batch_get"][-1]
    assert span.attributes == {
        "db.system": "tikv",
        "db.operation": "batch_get",
        "tikv.key_count": 3,
        "tikv.payload_bytes": 7 + 9,
    }


def test_raw_put_with_ttl_records_the_expiry(finished_spans) -> None:
    client = RawClient(cast("_native.RawClient", FakeRawClient()))

    client.put_with_ttl(b"key-1", b"value-1", 300)

    span = finished_spans()[-1]
    assert span.name == "tikv.put_with_ttl"
    assert span.attributes["tikv.ttl_secs"] == 300
    assert span.attributes["db.operation"] == "put_with_ttl"


def test_raw_scan_records_limit_and_the_scanned_range(finished_spans) -> None:
    client = RawClient(cast("_native.RawClient", FakeRawClient()))
    client.put(b"key-1", b"value-1")
    client.put(b"key-2", b"value-222")

    pairs = client.scan(b"key-1", None, limit=10)

    span = [s for s in finished_spans() if s.name == "tikv.scan"][-1]
    assert pairs == [(b"key-1", b"value-1"), (b"key-2", b"value-222")]
    assert span.attributes == {
        "db.system": "tikv",
        "db.operation": "scan",
        "tikv.limit": 10,
        "tikv.key_count": 2,
        "tikv.payload_bytes": 7 + 9,
    }


def test_raw_delete_records_the_deleted_key_count(finished_spans) -> None:
    client = RawClient(cast("_native.RawClient", FakeRawClient()))
    client.put(b"key-1", b"value-1")

    client.delete(b"key-1")

    span = finished_spans()[-1]
    assert span.name == "tikv.delete"
    assert span.attributes == {
        "db.system": "tikv",
        "db.operation": "delete",
        "tikv.key_count": 1,
    }


def test_backend_set_and_get_emit_nodestore_spans(finished_spans) -> None:
    storage = make_storage()

    storage.set("node-1", PAYLOAD)
    assert storage.get("node-1") == PAYLOAD
    assert storage.get("missing") is None

    set_span = [s for s in finished_spans() if s.name == "tikv.nodestore.set"][-1]
    assert set_span.attributes["db.system"] == "tikv"
    assert set_span.attributes["db.operation"] == "nodestore.set"
    assert set_span.attributes["tikv.key_count"] == 1
    # The backend reports the uncompressed payload size; the compressed
    # size lives on the raw-client span.
    set_size = set_span.attributes["tikv.payload_bytes"]
    assert set_size > 0

    hit, miss = [s for s in finished_spans() if s.name == "tikv.nodestore.get"]
    assert hit.attributes["tikv.payload_bytes"] == set_size
    assert "tikv.payload_bytes" not in miss.attributes


def test_backend_get_multi_records_the_requested_key_count(finished_spans) -> None:
    storage = make_storage()
    storage._set_bytes("node-1", b"data")

    result = storage._get_bytes_multi(["node-1", "absent"])

    span = [s for s in finished_spans() if s.name == "tikv.nodestore.get_multi"][-1]
    assert result == {"node-1": b"data", "absent": None}
    assert span.attributes == {
        "db.system": "tikv",
        "db.operation": "nodestore.get_multi",
        "tikv.key_count": 2,
        "tikv.payload_bytes": 4,
    }


def test_backend_spans_nest_the_raw_client_spans(finished_spans) -> None:
    storage = make_storage(RawClient(cast("_native.RawClient", FakeRawClient())))

    storage.set("node-1", PAYLOAD)

    spans = finished_spans()
    backend_span = next(s for s in spans if s.name == "tikv.nodestore.set")
    client_span = next(s for s in spans if s.name == "tikv.put")
    assert client_span.parent is not None
    assert client_span.parent.span_id == backend_span.context.span_id
    assert client_span.context.span_id != backend_span.context.span_id


def test_operations_run_clean_without_opentelemetry() -> None:
    """Blocking every `opentelemetry*` import must not break the operations."""
    # A `None` entry in sys.modules makes any (re)import of that name raise
    # ImportError — the same edge the guarded imports in `telemetry` respond to.
    blocked = [
        name
        for name in list(sys.modules)
        if name == "opentelemetry" or name.startswith("opentelemetry.")
    ]
    saved = {name: sys.modules[name] for name in blocked}
    for name in blocked:
        # The None entry is the canonical "blocked import" sentinel; the cast
        # is only needed because ModuleType is not Optional here.
        sys.modules[name] = cast("ModuleType", None)
    try:
        importlib.reload(telemetry)
        assert telemetry.tracer is None

        client = RawClient(cast("_native.RawClient", FakeRawClient()))
        client.put(b"key-1", b"value-1")
        assert client.get(b"key-1") == b"value-1"

        storage = make_storage(client)
        storage.set("node-1", PAYLOAD)
        assert storage.get("node-1") == PAYLOAD
        storage.delete("node-1")
    finally:
        sys.modules.update(saved)
        importlib.reload(telemetry)

    assert telemetry.tracer is not None
