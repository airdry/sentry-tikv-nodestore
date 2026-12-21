"""``sentry_sdk.traces`` spans emitted by TiKVNodeStorage.

Mirrors the span shapes of Sentry's built-in nodestore backends (see the
Bigtable backend): the byte-level getters are wrapped in bare ``@traces.trace``
decorators, while the deletes open explicit named spans carrying
``sentry.op``/``num_ids`` attributes.
"""

import pytest

from sentry_tikv_nodestore.backend import TiKVNodeStorage
from tests.fake_raw_client import FakeRawClient
from tests.real_sentry_base import span_events


def make_storage() -> TiKVNodeStorage:
    return TiKVNodeStorage(client=FakeRawClient(), pd_endpoints=["127.0.0.1:2379"])


@pytest.fixture(autouse=True)
def clear_span_events():
    span_events().clear()
    yield
    span_events().clear()


def test_get_bytes_is_wrapped_in_a_trace_span() -> None:
    make_storage()._get_bytes("node-1")

    assert any(
        e["method"] == "trace" and e["name"] == "TiKVNodeStorage._get_bytes" for e in span_events()
    )


def test_get_bytes_multi_is_wrapped_in_a_trace_span() -> None:
    make_storage()._get_bytes_multi(["node-1", "node-2"])

    assert any(
        e["method"] == "trace" and e["name"] == "TiKVNodeStorage._get_bytes_multi"
        for e in span_events()
    )


def test_set_bytes_opens_no_sentry_span() -> None:
    """Sentry's own backends do not open a span for writes; mirror that."""
    make_storage()._set_bytes("node-1", b"data")

    assert span_events() == []


def test_delete_opens_a_named_span() -> None:
    make_storage().delete("node-1")

    spans = [e for e in span_events() if e["name"] == "nodestore.tikv.delete"]
    assert len(spans) == 1
    assert spans[0]["attributes"] == {"sentry.op": "nodestore.tikv.delete"}


def test_delete_multi_opens_a_named_span_with_the_id_count() -> None:
    make_storage().delete_multi(["node-1", "node-2", "node-3"])

    spans = [e for e in span_events() if e["name"] == "nodestore.tikv.delete_multi"]
    assert len(spans) == 1
    assert spans[0]["attributes"] == {
        "sentry.op": "nodestore.tikv.delete_multi",
        "num_ids": 3,
    }
