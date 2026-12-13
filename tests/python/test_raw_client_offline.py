import socket
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest

import sentry_tikv_nodestore._native as _native
from sentry_tikv_nodestore import RawClient, TiKVConnectionError, TiKVError
from sentry_tikv_nodestore.raw_client import (
    DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE,
    DEFAULT_TIMEOUT_SECONDS,
)

PD_ENDPOINT = "127.0.0.1:2379"


@pytest.mark.parametrize("pd_endpoints", [[], [""]], ids=["empty-list", "empty-string"])
def test_connect_rejects_invalid_pd_endpoints(pd_endpoints: list[str]) -> None:
    with pytest.raises(TiKVError, match="PD endpoint"):
        RawClient.connect(pd_endpoints)


def test_connect_rejects_duplicated_pd_endpoint() -> None:
    with pytest.raises(TiKVError, match="duplicated PD endpoint"):
        RawClient.connect([PD_ENDPOINT, PD_ENDPOINT])


@pytest.mark.parametrize("timeout", [0.0, -1.0, float("nan"), float("inf")])
def test_connect_rejects_non_positive_timeout(timeout: float) -> None:
    with pytest.raises(TiKVError, match="timeout"):
        RawClient.connect([PD_ENDPOINT], timeout=timeout)


def test_connect_rejects_zero_grpc_message_size() -> None:
    with pytest.raises(TiKVError, match="grpc_max_decoding_message_size"):
        RawClient.connect([PD_ENDPOINT], grpc_max_decoding_message_size=0)


def test_connect_rejects_partial_mtls(tmp_path: Path) -> None:
    ca_path = tmp_path / "ca.pem"
    ca_path.write_bytes(b"ca")

    with pytest.raises(TiKVError, match="missing cert_path"):
        RawClient.connect([PD_ENDPOINT], ca_path=ca_path)


def test_connect_rejects_unreadable_cert_file(tmp_path: Path) -> None:
    missing = tmp_path / "missing.pem"

    with pytest.raises(TiKVError, match="ca_path is not a readable file"):
        RawClient.connect([PD_ENDPOINT], ca_path=missing, cert_path=missing, key_path=missing)


def test_connect_rejects_empty_keyspace() -> None:
    with pytest.raises(TiKVError, match="keyspace"):
        RawClient.connect([PD_ENDPOINT], keyspace="")


@pytest.fixture
def closed_port() -> int:
    """Reserve a localhost port and release it, so nothing listens there."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_validate_config_accepts_a_keyspace() -> None:
    _native.validate_config([PD_ENDPOINT], keyspace="KEYSPACE")


def test_validate_config_accepts_a_complete_mtls_triple(tmp_path: Path) -> None:
    certs = [tmp_path / name for name in ("ca.pem", "cert.pem", "key.pem")]
    for cert in certs:
        cert.write_bytes(b"pem")

    _native.validate_config([PD_ENDPOINT], ca_path=certs[0], cert_path=certs[1], key_path=certs[2])


def test_defaults_come_from_the_native_module() -> None:
    assert DEFAULT_TIMEOUT_SECONDS == _native.DEFAULT_TIMEOUT_SECONDS == 10.0
    assert (
        DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE
        == _native.DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE
        == 32 * 1024 * 1024
    )


def test_repr_delegates_to_the_native_client() -> None:
    class FakeNative:
        def __repr__(self) -> str:
            return 'RawClient(pd_endpoints=["127.0.0.1:2379"])'

    client = RawClient(cast("_native.RawClient", FakeNative()))

    assert repr(client) == 'RawClient(pd_endpoints=["127.0.0.1:2379"])'


def test_connect_to_unreachable_pd_raises_connection_error(closed_port: int) -> None:
    with pytest.raises(TiKVConnectionError):
        RawClient.connect([f"127.0.0.1:{closed_port}"], timeout=1.0)


@pytest.fixture
def gil_spinner() -> Iterator[list[int]]:
    """Spin in a background thread, counting only while it holds the GIL.

    The switch interval is stretched so the spinner runs when the main thread
    releases the GIL explicitly, not because of a periodic switch.
    """
    ticks: list[int] = []
    stop = threading.Event()
    started = threading.Event()

    def spin() -> None:
        started.set()
        while not stop.is_set():
            ticks.append(1)
            time.sleep(0)

    previous_interval = sys.getswitchinterval()
    sys.setswitchinterval(1.0)
    spinner = threading.Thread(target=spin)
    spinner.start()
    started.wait()
    try:
        yield ticks
    finally:
        stop.set()
        spinner.join()
        sys.setswitchinterval(previous_interval)


def test_connect_releases_the_gil(closed_port: int, gil_spinner: list[int]) -> None:
    ticks_before = len(gil_spinner)

    with pytest.raises(TiKVConnectionError):
        RawClient.connect([f"127.0.0.1:{closed_port}"], timeout=1.0)

    assert len(gil_spinner) > ticks_before, "no Python ran while the main thread was in connect"


def test_gil_spinner_harness_detects_a_held_gil(gil_spinner: list[int]) -> None:
    """Control for `test_connect_releases_the_gil`: a pure-Python busy loop keeps the GIL."""
    ticks_before = len(gil_spinner)
    deadline = time.perf_counter() + 0.2

    while time.perf_counter() < deadline:
        pass

    assert len(gil_spinner) == ticks_before
