"""Integration tests for TiKVNodeStorage against a live TiKV cluster.

Run via `mise run test-integration` (TIKV_PD_ENDPOINTS must point at the
single-node dev cluster). The Sentry base class is the genuine pinned
26.11.0 snapshot installed by ``tests/conftest.py``, so Node + Subkey
round-trips here exercise the same code path Sentry will.
"""

import os
import time
import uuid
from datetime import datetime, timedelta

import pytest

from sentry_tikv_nodestore.backend import TiKVNodeStorage
from sentry_tikv_nodestore.exceptions import TiKVError

PD_ENDPOINTS = os.environ.get("TIKV_PD_ENDPOINTS", "")
if not PD_ENDPOINTS:
    # Fail loudly instead of skipping: a green run must mean the cluster was exercised.
    raise RuntimeError("TIKV_PD_ENDPOINTS is not set; run via `mise run test-integration`")

pytestmark = pytest.mark.integration

PAYLOAD = {"message": "hello integration", "extra": os.urandom(16).hex()}


def node_id() -> str:
    return uuid.uuid4().hex


@pytest.fixture(scope="module")
def storage() -> TiKVNodeStorage:
    return TiKVNodeStorage(pd_endpoints=PD_ENDPOINTS.split(","))


@pytest.fixture(scope="module")
def ttl_storage() -> TiKVNodeStorage:
    return TiKVNodeStorage(pd_endpoints=PD_ENDPOINTS.split(","), default_ttl=2)


def test_bootstrap_probes_the_write_path(storage: TiKVNodeStorage) -> None:
    storage.bootstrap()


def test_bootstrap_probes_the_ttl_write_path(ttl_storage: TiKVNodeStorage) -> None:
    ttl_storage.bootstrap()


def test_validate_answers_for_the_keyspace(storage: TiKVNodeStorage) -> None:
    storage.validate()


def test_node_roundtrip(storage: TiKVNodeStorage) -> None:
    id = node_id()

    storage.set(id, PAYLOAD)
    assert storage.get(id) == PAYLOAD
    assert storage.get(node_id()) is None

    storage.delete(id)
    assert storage.get(id) is None


def test_subkey_roundtrip(storage: TiKVNodeStorage) -> None:
    id = node_id()

    storage.set_subkeys(id, {None: PAYLOAD, "reprocessing": {"message": "snapshot"}})
    try:
        assert storage.get(id) == PAYLOAD
        assert storage.get(id, subkey="reprocessing") == {"message": "snapshot"}
    finally:
        storage.delete(id)


def test_get_multi_returns_none_only_for_absent_ids(storage: TiKVNodeStorage) -> None:
    present = node_id()
    absent = node_id()
    storage.set(present, PAYLOAD)

    try:
        assert storage.get_multi([present, absent]) == {present: PAYLOAD, absent: None}
    finally:
        storage.delete(present)


def test_delete_multi_removes_every_node(storage: TiKVNodeStorage) -> None:
    ids = [node_id() for _ in range(3)]
    for id in ids:
        storage.set(id, PAYLOAD)

    storage.delete_multi(ids)

    assert storage.get_multi(ids) == dict.fromkeys(ids)


def test_payloads_are_stored_zstd_compressed(storage: TiKVNodeStorage) -> None:
    id = node_id()
    # A repetitive payload large enough for zstd to beat its frame overhead.
    payload = {"message": "hello integration", "blob": "sentry" * 1024}

    storage.set(id, payload)
    try:
        stored = storage.client.get(storage._key(id))
        assert stored is not None
        assert stored[0] == 0x01
    finally:
        storage.delete(id)


def test_per_write_ttl_expires_the_node(storage: TiKVNodeStorage) -> None:
    id = node_id()

    storage.set(id, PAYLOAD, ttl=timedelta(seconds=2))
    assert storage.get(id) == PAYLOAD
    remaining = storage.client.get_key_ttl_secs(storage._key(id))
    assert remaining is not None
    assert 0 < remaining <= 2

    time.sleep(2.5)
    assert storage.get(id) is None


def test_default_ttl_expires_every_write(ttl_storage: TiKVNodeStorage) -> None:
    id = node_id()

    ttl_storage.set(id, PAYLOAD)
    assert ttl_storage.get(id) == PAYLOAD

    time.sleep(2.5)
    assert ttl_storage.get(id) is None


def test_per_write_ttl_overrides_the_default(ttl_storage: TiKVNodeStorage) -> None:
    id = node_id()

    ttl_storage.set(id, PAYLOAD, ttl=timedelta(seconds=120))
    try:
        remaining = ttl_storage.client.get_key_ttl_secs(ttl_storage._key(id))
        assert remaining is not None
        assert remaining > 100
    finally:
        ttl_storage.delete(id)


def test_key_prefix_isolates_namespaces(storage: TiKVNodeStorage) -> None:
    other = TiKVNodeStorage(pd_endpoints=PD_ENDPOINTS.split(","), key_prefix=b"integration-other:")
    id = node_id()

    storage.set(id, PAYLOAD)
    try:
        assert other.get(id) is None
    finally:
        storage.delete(id)


def test_oversized_payload_is_rejected_before_hitting_tikv(storage: TiKVNodeStorage) -> None:
    id = node_id()

    with pytest.raises(TiKVError, match="safe Raft threshold"):
        storage.set_bytes(id, os.urandom(7 * 1024 * 1024))

    assert storage.client.get(storage._key(id)) is None


def test_cleanup_is_a_noop(storage: TiKVNodeStorage) -> None:
    id = node_id()
    storage.set(id, PAYLOAD)

    try:
        storage.cleanup(datetime(2020, 1, 1))
        assert storage.get(id) == PAYLOAD
    finally:
        storage.delete(id)
