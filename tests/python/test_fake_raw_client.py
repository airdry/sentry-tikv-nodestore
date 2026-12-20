"""The in-memory double must honour the same contract as the live `RawClient`."""

import pytest

from sentry_tikv_nodestore.exceptions import TiKVError
from tests.fake_raw_client import FakeRawClient


@pytest.fixture
def clock() -> list[float]:
    """A mutable clock the fake reads, so TTL expiry is deterministic."""
    return [1000.0]


@pytest.fixture
def client(clock: list[float]) -> FakeRawClient:
    return FakeRawClient(clock=lambda: clock[0])


def test_put_with_ttl_expires_the_key(client: FakeRawClient, clock: list[float]) -> None:
    client.put_with_ttl(b"k", b"v", 10)
    assert client.get(b"k") == b"v"
    assert client.get_key_ttl_secs(b"k") == 10

    clock[0] += 11

    assert client.get(b"k") is None
    assert client.get_key_ttl_secs(b"k") is None


def test_put_without_ttl_never_expires(client: FakeRawClient, clock: list[float]) -> None:
    client.put(b"k", b"v")

    clock[0] += 10_000

    assert client.get(b"k") == b"v"


def test_batch_get_returns_only_existing_keys(client: FakeRawClient) -> None:
    client.put(b"here", b"v")

    assert client.batch_get([b"here", b"missing"]) == {b"here": b"v"}


def test_batch_put_with_ttl_applies_one_ttl_to_every_pair(
    client: FakeRawClient,
) -> None:
    client.batch_put_with_ttl([(b"a", b"1"), (b"b", b"2")], 30)

    assert client.get_key_ttl_secs(b"a") == 30
    assert client.get_key_ttl_secs(b"b") == 30


def test_batch_delete_ignores_missing_keys(client: FakeRawClient) -> None:
    client.put(b"a", b"1")

    client.batch_delete([b"a", b"missing"])

    assert client.get(b"a") is None


def test_delete_range_honours_half_open_bounds(client: FakeRawClient) -> None:
    for key in (b"a", b"b", b"c"):
        client.put(key, b"v")

    client.delete_range(b"b", b"c")

    assert client.scan_keys(None, None) == [b"a", b"c"]


def test_delete_range_can_be_unbounded(client: FakeRawClient) -> None:
    for key in (b"a", b"b"):
        client.put(key, b"v")

    client.delete_range(b"a", None, include_end=True)

    assert client.scan_keys(None, None) == []


def test_scan_returns_pairs_in_key_order_up_to_the_limit(client: FakeRawClient) -> None:
    for key, value in ((b"c", b"3"), (b"a", b"1"), (b"b", b"2")):
        client.put(key, value)

    assert client.scan(None, None, limit=2) == [(b"a", b"1"), (b"b", b"2")]


def test_scan_honours_inclusive_bounds(client: FakeRawClient) -> None:
    for key in (b"a", b"b", b"c"):
        client.put(key, b"v")

    assert client.scan_keys(b"b", b"c", include_start=False, include_end=False) == []
    assert client.scan_keys(b"b", b"c", include_start=True, include_end=True) == [b"b", b"c"]


def test_scan_in_reverse_returns_descending_keys(client: FakeRawClient) -> None:
    for key in (b"a", b"b", b"c"):
        client.put(key, b"v")

    assert client.scan_keys(b"a", b"c", include_end=True, reverse=True) == [b"c", b"b", b"a"]


def test_scan_in_reverse_with_an_unbounded_end_is_rejected(client: FakeRawClient) -> None:
    with pytest.raises(TiKVError, match="reverse scan requires an explicit `end`"):
        client.scan_keys(b"a", None, reverse=True)


def test_with_cf_isolates_data(client: FakeRawClient) -> None:
    client.put(b"k", b"default")

    assert client.with_cf("write").get(b"k") is None
    assert client.get(b"k") == b"default"


def test_with_cf_rejects_an_unknown_column_family(client: FakeRawClient) -> None:
    with pytest.raises(TiKVError, match="nope"):
        client.with_cf("nope")
