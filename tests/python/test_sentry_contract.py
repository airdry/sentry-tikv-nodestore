"""Contract tests against the real Sentry NodeStorage base class.

One pinned release per supported Sentry line (24.12.2, 25.12.1, 26.11.0;
see tests/real_sentry_base.py). These tests exercise the backend through the
real base class public API — set/get delegation, subkeys, batched get_multi,
delete — so the compatibility claim is verified, not assumed.
"""

import pytest

from tests.fake_raw_client import FakeRawClient
from tests.real_sentry_base import SUPPORTED_SENTRY_LINES, install_sentry_fixtures
from tests.recording_client import RecordingRawClient

PAYLOAD = {"message": "hello contract"}


@pytest.fixture
def real_backend(request):
    version = request.param
    install, uninstall = install_sentry_fixtures(version)
    real_cls, backend_cls = install()
    client = RecordingRawClient(FakeRawClient())
    storage = backend_cls(client=client, pd_endpoints=["127.0.0.1:2379"])
    yield version, real_cls, storage, client
    uninstall()


@pytest.mark.parametrize("real_backend", SUPPORTED_SENTRY_LINES, indirect=True)
def test_backend_subclasses_the_real_node_storage(real_backend):
    _version, real_cls, storage, _client = real_backend

    assert isinstance(storage, real_cls)


@pytest.mark.parametrize("real_backend", SUPPORTED_SENTRY_LINES, indirect=True)
def test_set_and_get_through_the_real_base_class(real_backend):
    _version, _real_cls, storage, _client = real_backend

    storage.set("node-1", PAYLOAD)

    assert storage.get("node-1") == PAYLOAD
    assert storage.get("missing") is None


@pytest.mark.parametrize("real_backend", SUPPORTED_SENTRY_LINES, indirect=True)
def test_get_multi_returns_entry_for_every_requested_id(real_backend):
    _version, _real_cls, storage, _client = real_backend

    storage.set("node-1", PAYLOAD)
    storage.set("node-2", {"message": "second"})

    result = storage.get_multi(["node-1", "node-2", "missing"])

    assert result == {"node-1": PAYLOAD, "node-2": {"message": "second"}, "missing": None}


@pytest.mark.parametrize("real_backend", SUPPORTED_SENTRY_LINES, indirect=True)
def test_get_multi_is_served_by_a_single_batched_request(real_backend):
    _version, _real_cls, storage, client = real_backend

    storage.set("node-1", PAYLOAD)
    storage.set("node-2", {"message": "second"})

    result = storage.get_multi(["node-1", "node-2", "missing"])

    assert result["node-1"] == PAYLOAD
    # One batched round-trip; no per-ID gets.
    assert client.counts["batch_get"] == 1
    assert client.counts["get"] == 0


@pytest.mark.parametrize("real_backend", SUPPORTED_SENTRY_LINES, indirect=True)
def test_subkeys_roundtrip_through_the_real_base_class(real_backend):
    _version, _real_cls, storage, _client = real_backend

    storage.set_subkeys("node-1", {None: PAYLOAD, "reprocessing": {"message": "snapshot"}})

    assert storage.get("node-1") == PAYLOAD
    assert storage.get("node-1", subkey="reprocessing") == {"message": "snapshot"}


@pytest.mark.parametrize("real_backend", SUPPORTED_SENTRY_LINES, indirect=True)
def test_delete_through_the_real_base_class(real_backend):
    _version, _real_cls, storage, _client = real_backend

    storage.set("node-1", PAYLOAD)
    assert storage.get("node-1") == PAYLOAD

    storage.delete("node-1")
    assert storage.get("node-1") is None
