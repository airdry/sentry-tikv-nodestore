"""Storage metrics and error counters recorded by TiKVNodeStorage.

Sizes, ratios, throughputs, and latencies are asserted against the pinned
release snapshots of Sentry's own ``measure_storage_operation`` (26.11.0 by
default), and the fallback path is asserted against the 24.12.2 line, where
``sentry.objectstore.metrics`` does not exist and the package emits the same
series through ``sentry.utils.metrics`` instead.
"""

import sys
from typing import Any

import pytest

from sentry_tikv_nodestore.backend import TiKVNodeStorage
from sentry_tikv_nodestore.exceptions import TiKVServerError, TiKVTimeoutError
from tests.fake_raw_client import FakeRawClient
from tests.real_sentry_base import install_sentry_fixtures, metric_events
from tests.recording_client import RecordingRawClient

PD_ENDPOINTS = ["127.0.0.1:2379"]
COMPRESSIBLE = b"hello world " * 1000


def make_storage(client: Any = None) -> TiKVNodeStorage:
    return TiKVNodeStorage(
        client=client if client is not None else FakeRawClient(), pd_endpoints=PD_ENDPOINTS
    )


def storage_events() -> list[dict[str, Any]]:
    """The metric events the backend itself emitted (``storage.*``/``nodestore.tikv.*``)."""
    return [e for e in metric_events() if e["name"].startswith("storage.")]


@pytest.fixture(autouse=True)
def clear_metric_events():
    metric_events().clear()
    yield
    metric_events().clear()


def test_the_default_install_provides_the_real_objectstore_metrics() -> None:
    assert "sentry.objectstore.metrics" in sys.modules


def test_put_records_sizes_ratio_throughputs_and_latency() -> None:
    storage = make_storage()

    storage._set_bytes("node-1", COMPRESSIBLE)

    names = {(e["method"], e["name"]) for e in storage_events()}
    assert ("timing", "storage.put.latency") in names
    assert ("distribution", "storage.put.size") in names
    assert ("distribution", "storage.put.throughput") in names
    assert ("distribution", "storage.put.inverse_throughput") in names
    assert ("distribution", "storage.put.compression_ratio") in names

    sizes = {
        e["tags"]["compression"]: e["value"]
        for e in storage_events()
        if e["name"] == "storage.put.size"
    }
    stored = storage.client.get(b"sentry:node-1")
    assert sizes["none"] == len(COMPRESSIBLE)
    assert sizes["zstd"] == len(stored)
    assert sizes["zstd"] < sizes["none"]

    for e in storage_events():
        assert e["tags"]["usecase"] == "nodestore"


def test_get_records_both_sizes_for_a_hit() -> None:
    storage = make_storage()
    storage._set_bytes("node-1", COMPRESSIBLE)
    metric_events().clear()

    payload = storage._get_bytes("node-1")

    names = {(e["method"], e["name"]) for e in storage_events()}
    assert ("timing", "storage.get.latency") in names
    assert ("distribution", "storage.get.size") in names
    assert ("distribution", "storage.get.compression_ratio") in names
    sizes = {
        e["tags"]["compression"]: e["value"]
        for e in storage_events()
        if e["name"] == "storage.get.size"
    }
    assert sizes["none"] == len(payload)
    stored = storage.client.get(b"sentry:node-1")
    assert sizes["zstd"] == len(stored)


def test_get_records_only_latency_for_a_miss() -> None:
    storage = make_storage()

    assert storage._get_bytes("missing") is None

    assert {(e["method"], e["name"]) for e in storage_events()} == {
        ("timing", "storage.get.latency")
    }


@pytest.mark.parametrize(
    ("op", "metric"),
    [
        ("get_multi", "storage.get-multi.latency"),
        ("delete", "storage.delete.latency"),
        ("delete_multi", "storage.delete-multi.latency"),
    ],
)
def test_batched_and_delete_operations_record_latency_only(op: str, metric: str) -> None:
    storage = make_storage()
    if op == "get_multi":
        storage._get_bytes_multi(["node-1", "node-2"])
    elif op == "delete":
        storage.delete("node-1")
    else:
        storage.delete_multi(["node-1", "node-2"])

    assert {(e["method"], e["name"]) for e in storage_events()} == {("timing", metric)}


def test_client_errors_increment_the_error_counter() -> None:
    client = RecordingRawClient(FakeRawClient())
    client.failures["get"] = TiKVServerError("region unavailable")
    storage = make_storage(client)

    with pytest.raises(TiKVServerError):
        storage._get_bytes("node-1")

    error = [e for e in metric_events() if e["name"] == "nodestore.tikv.error"]
    assert len(error) == 1
    assert error[0]["method"] == "incr"
    assert error[0]["tags"] == {"operation": "get", "type": "TiKVServerError"}


def test_timeouts_increment_the_error_and_timeout_counters() -> None:
    client = RecordingRawClient(FakeRawClient())
    client.failures["get"] = TiKVTimeoutError("deadline exceeded")
    storage = make_storage(client)

    with pytest.raises(TiKVTimeoutError):
        storage._get_bytes("node-1")

    nodestore = [e for e in metric_events() if e["name"].startswith("nodestore.tikv.")]
    assert {(e["name"], e["tags"].get("operation")) for e in nodestore} == {
        ("nodestore.tikv.error", "get"),
        ("nodestore.tikv.timeout", "get"),
    }


def test_sentry_24_line_falls_back_and_emits_the_same_series() -> None:
    """Sentry 24.x lacks ``sentry.objectstore.metrics``; the fallback must match it."""
    install, uninstall = install_sentry_fixtures("24.12.2")
    try:
        install()
        assert "sentry.objectstore.metrics" not in sys.modules

        storage = make_storage()
        metric_events().clear()
        storage._set_bytes("node-1", COMPRESSIBLE)

        names = {(e["method"], e["name"]) for e in storage_events()}
        assert ("timing", "storage.put.latency") in names
        assert ("distribution", "storage.put.size") in names
        assert ("distribution", "storage.put.compression_ratio") in names
        assert ("distribution", "storage.put.throughput") in names
        assert ("distribution", "storage.put.inverse_throughput") in names

        sizes = {
            e["tags"]["compression"]: e["value"]
            for e in storage_events()
            if e["name"] == "storage.put.size"
        }
        assert sizes["none"] == len(COMPRESSIBLE)
        assert 0 < sizes["zstd"] < sizes["none"]
        for e in storage_events():
            assert e["tags"]["usecase"] == "nodestore"
    finally:
        uninstall()
