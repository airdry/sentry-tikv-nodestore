"""Type stubs for the PyO3 extension module `sentry_tikv_nodestore._native`."""

from collections.abc import Sequence
from os import PathLike

DEFAULT_TIMEOUT_SECONDS: float
DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE: int

def validate_config(
    pd_endpoints: Sequence[str],
    timeout: float | None = None,
    grpc_max_decoding_message_size: int | None = None,
    ca_path: str | PathLike[str] | None = None,
    cert_path: str | PathLike[str] | None = None,
    key_path: str | PathLike[str] | None = None,
    keyspace: str | None = None,
) -> None: ...

class RawClient:
    def __init__(
        self,
        pd_endpoints: Sequence[str],
        timeout: float | None = None,
        grpc_max_decoding_message_size: int | None = None,
        ca_path: str | PathLike[str] | None = None,
        cert_path: str | PathLike[str] | None = None,
        key_path: str | PathLike[str] | None = None,
        keyspace: str | None = None,
    ) -> None: ...
    def get(self, key: bytes) -> bytes | None: ...
    def put(self, key: bytes, value: bytes) -> None: ...
    def delete(self, key: bytes) -> None: ...
    def __repr__(self) -> str: ...
