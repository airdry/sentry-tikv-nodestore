import os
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
