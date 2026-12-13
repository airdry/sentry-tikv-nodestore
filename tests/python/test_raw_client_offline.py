from pathlib import Path

import pytest

from sentry_tikv_nodestore import RawClient, TiKVConnectionError, TiKVError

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


def test_connect_to_unreachable_pd_raises_connection_error() -> None:
    with pytest.raises(TiKVConnectionError):
        RawClient.connect(["127.0.0.1:1"], timeout=1.0)
