"""End-to-end smoke test for the built wheel.

Runs in a throwaway virtualenv that contains ONLY the wheel, installed via
``pip install --no-deps``: no Poetry, no Rust toolchain, no project venv.
The Sentry host interfaces the plugin expects (``sentry_sdk`` and the
``NodeStorage`` base class) are stood in from the same pinned release
snapshots the test suite uses, playing the role of the host application
that provides them in production.

Launched by ``scripts/smoke-test.sh`` (``mise run test-smoke``); requires
``TIKV_PD_ENDPOINTS`` to point at the live dev cluster.
"""

import importlib.metadata
import os
import sys
import time
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tests.real_sentry_base import install_default  # noqa: E402

install_default()

from sentry_tikv_nodestore.backend import TiKVNodeStorage  # noqa: E402


def require_zero_runtime_dependencies() -> None:
    """Assert the installed wheel declares no mandatory Python dependencies."""
    requires = importlib.metadata.requires("sentry-tikv-nodestore")
    if requires:
        raise AssertionError(
            "the wheel must declare zero mandatory Python runtime dependencies, "
            f"got: {sorted(requires)}"
        )


def main() -> None:
    """Run the full cycle: metadata check, then a live read/write/TTL/delete pass."""
    require_zero_runtime_dependencies()

    pd_endpoints = os.environ["TIKV_PD_ENDPOINTS"].split(",")
    storage = TiKVNodeStorage(pd_endpoints=pd_endpoints)
    ttl_storage = TiKVNodeStorage(pd_endpoints=pd_endpoints, default_ttl=2)

    storage.bootstrap()
    storage.validate()

    payload = {"message": "hello smoke test", "blob": "sentry" * 1024}

    # Read/write/delete round-trip, including the batched read path.
    id = uuid.uuid4().hex
    storage.set(id, payload)
    assert storage.get(id) == payload
    absent = uuid.uuid4().hex
    assert storage.get_multi([id, absent]) == {id: payload, absent: None}
    storage.delete(id)
    assert storage.get(id) is None

    # Subkeys share the node's key and TTL path.
    id = uuid.uuid4().hex
    storage.set_subkeys(id, {None: payload, "reprocessing": {"message": "snapshot"}})
    try:
        assert storage.get(id) == payload
        assert storage.get(id, subkey="reprocessing") == {"message": "snapshot"}
    finally:
        storage.delete(id)

    # Batched delete.
    ids = [uuid.uuid4().hex for _ in range(3)]
    for node in ids:
        storage.set(node, payload)
    storage.delete_multi(ids)
    assert storage.get_multi(ids) == dict.fromkeys(ids)

    # Retention: default_ttl expires the node without any cleanup pass.
    id = uuid.uuid4().hex
    ttl_storage.set(id, payload)
    assert ttl_storage.get(id) == payload
    time.sleep(2.5)
    assert ttl_storage.get(id) is None

    print("smoke test: full TiKVNodeStorage cycle against TiKV passed")


if __name__ == "__main__":
    main()
