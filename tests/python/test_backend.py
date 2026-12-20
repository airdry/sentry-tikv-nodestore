"""Offline tests for TiKVNodeStorage against the real Sentry base (26.11.0).

The storage talks to a FakeRawClient, so these tests cover the backend logic
— flat keys, compression, TTL resolution, fail-fast errors, batching —
without a live cluster. The Sentry base class is the genuine pinned release
installed by ``tests/conftest.py``.
"""

import os
from datetime import datetime, timedelta
from typing import Any

import pytest

from sentry_tikv_nodestore.backend import RawKVClient, TiKVNodeStorage
from sentry_tikv_nodestore.exceptions import TiKVError, TiKVServerError
from tests.fake_raw_client import FakeRawClient
from tests.recording_client import RecordingRawClient

PD_ENDPOINTS = ["127.0.0.1:2379"]
PAYLOAD = {"message": "hello world"}


def make_storage(client: RawKVClient | None = None, **options: Any) -> TiKVNodeStorage:
    return TiKVNodeStorage(client=client, pd_endpoints=PD_ENDPOINTS, **options)


def test_set_and_get_roundtrip() -> None:
    storage = make_storage(FakeRawClient())

    storage.set("node-1", PAYLOAD)

    assert storage.get("node-1") == PAYLOAD


def test_get_returns_none_for_an_absent_node() -> None:
    storage = make_storage(FakeRawClient())

    assert storage.get("missing") is None


def test_get_multi_returns_none_only_for_absent_ids() -> None:
    client = RecordingRawClient(FakeRawClient())
    storage = make_storage(client)
    storage.set("node-1", PAYLOAD)
    storage.set("node-2", {"message": "second"})

    result = storage.get_multi(["node-1", "node-2", "missing"])

    assert result == {"node-1": PAYLOAD, "node-2": {"message": "second"}, "missing": None}
    # One batched round-trip; no per-ID gets.
    assert client.counts["batch_get"] == 1
    assert client.counts["get"] == 0


def test_subkeys_roundtrip_through_the_base_class() -> None:
    storage = make_storage(FakeRawClient())

    storage.set_subkeys("node-1", {None: PAYLOAD, "reprocessing": {"message": "snapshot"}})

    assert storage.get("node-1") == PAYLOAD
    assert storage.get("node-1", subkey="reprocessing") == {"message": "snapshot"}


def test_keys_are_the_flat_prefix_plus_node_id() -> None:
    storage = make_storage(FakeRawClient())

    assert storage._key("abc") == b"sentry:abc"


def test_key_prefix_is_configurable() -> None:
    client = FakeRawClient()
    storage = make_storage(client, key_prefix=b"tenant-a:")

    storage.set("node-1", PAYLOAD)

    assert storage._key("node-1") == b"tenant-a:node-1"
    assert client.get(b"tenant-a:node-1") is not None


def test_compressible_payloads_are_stored_zstd() -> None:
    client = FakeRawClient()
    storage = make_storage(client)
    data = b"sentry" * 1024

    storage.set_bytes("node-1", data)

    stored = client.get(storage._key("node-1"))
    assert stored is not None
    assert stored[0] == 0x01
    assert len(stored) < len(data)


def test_incompressible_payloads_are_stored_raw() -> None:
    client = FakeRawClient()
    storage = make_storage(client)
    data = os.urandom(64)

    storage.set_bytes("node-1", data)

    stored = client.get(storage._key("node-1"))
    assert stored is not None
    assert stored[0] == 0x00
    assert storage.get_bytes("node-1") == data


def test_oversized_payload_is_rejected_before_hitting_tikv() -> None:
    client = RecordingRawClient(FakeRawClient())
    storage = make_storage(client)

    with pytest.raises(TiKVError, match="safe Raft threshold"):
        storage.set_bytes("node-1", os.urandom(7 * 1024 * 1024))

    assert client.counts["put"] == 0
    assert client.counts["put_with_ttl"] == 0


def test_default_ttl_is_applied_to_every_write() -> None:
    client = FakeRawClient()
    storage = make_storage(client, default_ttl=60)

    storage.set("node-1", PAYLOAD)

    assert client.get_key_ttl_secs(storage._key("node-1")) == 60


def test_per_write_ttl_overrides_the_default() -> None:
    client = FakeRawClient()
    storage = make_storage(client, default_ttl=600)

    storage.set("node-1", PAYLOAD, ttl=timedelta(seconds=60))

    assert client.get_key_ttl_secs(storage._key("node-1")) == 60


def test_nodes_expire_after_their_ttl() -> None:
    now = [0.0]
    client = FakeRawClient(clock=lambda: now[0])
    storage = make_storage(client)

    storage.set("node-1", PAYLOAD, ttl=timedelta(seconds=60))
    assert storage.get("node-1") == PAYLOAD

    now[0] = 61.0
    assert storage.get("node-1") is None


@pytest.mark.parametrize(
    "ttl",
    [timedelta(seconds=0), timedelta(seconds=-1), timedelta(microseconds=500)],
    ids=["zero", "negative", "fractional"],
)
def test_invalid_write_ttl_is_rejected_without_writing(ttl: timedelta) -> None:
    client = RecordingRawClient(FakeRawClient())
    storage = make_storage(client)

    with pytest.raises(TiKVError, match="ttl must be a positive whole number"):
        storage.set("node-1", PAYLOAD, ttl=ttl)

    assert client.counts["put"] == 0
    assert client.counts["put_with_ttl"] == 0


def test_corrupt_payload_fails_fast_instead_of_returning_garbage() -> None:
    client = FakeRawClient()
    storage = make_storage(client)
    client.put(storage._key("node-1"), b"\x09junk")

    with pytest.raises(TiKVError, match="unknown payload format header"):
        storage.get("node-1")


def test_client_errors_propagate_fail_fast() -> None:
    client = RecordingRawClient(FakeRawClient())
    client.failures["get"] = TiKVServerError("region unavailable")
    client.failures["put"] = TiKVServerError("raft proposal dropped")
    storage = make_storage(client)

    with pytest.raises(TiKVServerError, match="region unavailable"):
        storage.get("node-1")
    with pytest.raises(TiKVServerError, match="raft proposal dropped"):
        storage.set("node-1", PAYLOAD)


def test_delete_and_delete_multi_are_batched() -> None:
    client = RecordingRawClient(FakeRawClient())
    storage = make_storage(client)
    storage.set("node-1", PAYLOAD)
    storage.set("node-2", PAYLOAD)
    storage.set("node-3", PAYLOAD)

    storage.delete("node-1")
    storage.delete_multi(["node-2", "node-3"])

    assert storage.get("node-1") is None
    assert storage.get_multi(["node-2", "node-3"]) == {"node-2": None, "node-3": None}
    assert client.counts["delete"] == 1
    assert client.counts["batch_delete"] == 1


def test_cleanup_is_a_noop() -> None:
    storage = make_storage(FakeRawClient())
    storage.set("node-1", PAYLOAD)

    storage.cleanup(datetime(2020, 1, 1))

    assert storage.get("node-1") == PAYLOAD


def test_validate_probes_the_cluster_with_a_read() -> None:
    client = RecordingRawClient(FakeRawClient())
    storage = make_storage(client)

    storage.validate()

    assert client.counts["get"] == 1


def test_bootstrap_probes_the_write_path() -> None:
    client = RecordingRawClient(FakeRawClient())
    storage = make_storage(client)

    storage.bootstrap()

    assert client.counts["put"] == 1
    assert client.counts["get"] == 1
    assert client.counts["delete"] == 1


def test_bootstrap_probes_the_ttl_write_path_when_default_ttl_is_set() -> None:
    client = RecordingRawClient(FakeRawClient())
    storage = make_storage(client, default_ttl=60)

    storage.bootstrap()

    assert client.counts["put_with_ttl"] == 1
    assert client.counts["put"] == 0
    assert client.counts["delete"] == 1


def test_bootstrap_failure_with_default_ttl_names_the_likely_cause() -> None:
    client = RecordingRawClient(FakeRawClient())
    client.failures["put_with_ttl"] = TiKVServerError("ttl is not enabled")
    storage = make_storage(client, default_ttl=60)

    with pytest.raises(TiKVError, match=r"storage\.enable-ttl"):
        storage.bootstrap()
