import os
import time
import uuid

import pytest

from sentry_tikv_nodestore import RawClient

PD_ENDPOINTS = os.environ.get("TIKV_PD_ENDPOINTS", "")
if not PD_ENDPOINTS:
    # Fail loudly instead of skipping: a green run must mean the cluster was exercised.
    raise RuntimeError("TIKV_PD_ENDPOINTS is not set; run via `mise run test-integration`")

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def client() -> RawClient:
    return RawClient.connect(PD_ENDPOINTS.split(","))


def test_put_get_delete_roundtrip(client: RawClient) -> None:
    key = uuid.uuid4().bytes
    value = b"payload:" + os.urandom(64)

    client.put(key, value)
    assert client.get(key) == value

    client.delete(key)
    assert client.get(key) is None


def test_repr_lists_pd_endpoints(client: RawClient) -> None:
    assert repr(client) == f'RawClient(pd_endpoints=["{PD_ENDPOINTS}"])'


def test_get_missing_key_returns_none(client: RawClient) -> None:
    assert client.get(uuid.uuid4().bytes) is None


def test_delete_missing_key_is_idempotent(client: RawClient) -> None:
    key = uuid.uuid4().bytes

    client.delete(key)
    client.delete(key)


def test_put_overwrites_existing_value(client: RawClient) -> None:
    key = uuid.uuid4().bytes
    client.put(key, b"old")

    client.put(key, b"new")

    assert client.get(key) == b"new"
    client.delete(key)


def test_large_value_roundtrip(client: RawClient) -> None:
    key = uuid.uuid4().bytes
    value = os.urandom(1024 * 1024)

    client.put(key, value)
    assert client.get(key) == value
    client.delete(key)


def _prefix() -> bytes:
    return b"it/" + uuid.uuid4().bytes + b"/"


def test_put_with_ttl_expires_the_key(client: RawClient) -> None:
    key = _prefix() + b"k"
    client.put_with_ttl(key, b"expiring", 2)

    assert client.get(key) == b"expiring"
    assert client.get_key_ttl_secs(key) in (1, 2)

    time.sleep(3)

    assert client.get(key) is None
    assert client.get_key_ttl_secs(key) is None


def test_batch_operations(client: RawClient) -> None:
    prefix = _prefix()
    keys = [prefix + bytes([i]) for i in range(3)]
    client.batch_put([(keys[0], b"a"), (keys[1], b"b")])

    assert client.batch_get(keys) == {keys[0]: b"a", keys[1]: b"b"}

    client.batch_put_with_ttl([(keys[2], b"c")], 300)
    assert client.get_key_ttl_secs(keys[2]) == 300

    client.batch_delete(keys[:2])
    assert client.batch_get(keys) == {keys[2]: b"c"}

    client.delete_range(prefix, prefix + b"\xff")
    assert client.scan_keys(prefix, prefix + b"\xff") == []


def test_scan_honours_bounds_limit_and_reverse(client: RawClient) -> None:
    prefix = _prefix()
    for suffix in (b"a", b"b", b"c"):
        client.put(prefix + suffix, suffix)

    end = prefix + b"\xff"
    assert client.scan(prefix, end) == [(prefix + s, s) for s in (b"a", b"b", b"c")]
    assert client.scan_keys(prefix, end, limit=2) == [prefix + b"a", prefix + b"b"]
    assert client.scan_keys(prefix + b"b", prefix + b"c", include_end=True, reverse=True) == [
        prefix + b"c",
        prefix + b"b",
    ]
    assert client.scan_keys(prefix + b"b", prefix + b"c", include_start=False) == []

    client.delete_range(prefix, end)


def test_with_cf_isolates_data(client: RawClient) -> None:
    key = _prefix()
    client.put(key, b"default")

    assert client.with_cf("write").get(key) is None
    assert client.get(key) == b"default"
    client.delete(key)
