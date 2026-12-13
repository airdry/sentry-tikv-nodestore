import os
import uuid

import pytest

from sentry_tikv_nodestore import RawClient

PD_ENDPOINTS = os.environ.get("TIKV_PD_ENDPOINTS", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not PD_ENDPOINTS, reason="TIKV_PD_ENDPOINTS is not set"),
]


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
