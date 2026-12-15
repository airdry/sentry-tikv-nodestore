import socket
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest

import sentry_tikv_nodestore._native as _native
from sentry_tikv_nodestore import RawClient, TiKVConnectionError, TiKVError, TiKVTimeoutError
from sentry_tikv_nodestore.raw_client import (
    DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE,
    DEFAULT_TIMEOUT_SECONDS,
)

PD_ENDPOINT = "127.0.0.1:2379"
# RFC 5737: packets to this address are dropped, so the TCP handshake never completes.
BLACKHOLE_ENDPOINT = "192.0.2.1:2379"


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


def test_connect_timeout_bounds_the_connect_call(closed_port: int) -> None:
    """A blackholed PD endpoint must fail within the configured timeout, not minutes."""
    started = time.perf_counter()

    with pytest.raises(TiKVTimeoutError):
        RawClient.connect([BLACKHOLE_ENDPOINT], timeout=1.0)

    assert time.perf_counter() - started < 10.0


@pytest.mark.parametrize("timeout", [1e20, 1e308])
def test_connect_rejects_out_of_range_timeout(timeout: float) -> None:
    with pytest.raises(TiKVError, match="timeout"):
        RawClient.connect([PD_ENDPOINT], timeout=timeout)


@pytest.mark.parametrize("pd_endpoints", ["pd:2379", b"pd:2379"], ids=["str", "bytes"])
def test_connect_rejects_a_single_endpoint_string(pd_endpoints: object) -> None:
    with pytest.raises(TiKVError, match="PD endpoints"):
        RawClient.connect(pd_endpoints)  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    "endpoint",
    ["pd", "pd:2379:1", "http://pd:2379", "pd:0", "pd:99999", "pd:abc", " pd:2379"],
    ids=[
        "no-port",
        "two-ports",
        "scheme",
        "zero-port",
        "port-overflow",
        "non-numeric-port",
        "space",
    ],
)
def test_connect_rejects_malformed_pd_endpoint(endpoint: str) -> None:
    with pytest.raises(TiKVError, match="PD endpoint"):
        RawClient.connect([endpoint])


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


@pytest.fixture
def stalled_pd() -> Iterator[str]:
    """A localhost TCP server that accepts connections and never answers.

    A client blocked on this server stays inside `connect` until its timeout
    expires, which gives the GIL test a deterministic blocking window.
    """
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        accepted: list[socket.socket] = []
        stop = threading.Event()

        def accept() -> None:
            listener.settimeout(0.1)
            while not stop.is_set():
                try:
                    accepted.append(listener.accept()[0])
                except TimeoutError:
                    continue

        acceptor = threading.Thread(target=accept)
        acceptor.start()
        try:
            yield f"127.0.0.1:{listener.getsockname()[1]}"
        finally:
            stop.set()
            acceptor.join()
            for conn in accepted:
                conn.close()


def test_connect_releases_the_gil(stalled_pd: str, gil_spinner: list[int]) -> None:
    ticks_before = len(gil_spinner)

    with pytest.raises(TiKVTimeoutError):
        RawClient.connect([stalled_pd], timeout=1.0)

    assert len(gil_spinner) > ticks_before, "no Python ran while the main thread was in connect"


def test_gil_spinner_harness_detects_a_held_gil(gil_spinner: list[int]) -> None:
    """Control for `test_connect_releases_the_gil`: a pure-Python busy loop keeps the GIL."""
    ticks_before = len(gil_spinner)
    deadline = time.perf_counter() + 0.2

    while time.perf_counter() < deadline:
        pass

    assert len(gil_spinner) == ticks_before
