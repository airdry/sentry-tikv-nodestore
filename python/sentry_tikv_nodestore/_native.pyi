"""Type stubs for the PyO3 extension module `sentry_tikv_nodestore._native`."""

from collections.abc import Sequence
from os import PathLike

DEFAULT_TIMEOUT_SECONDS: float
DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE: int
MAX_STORED_PAYLOAD_BYTES: int

def compress_payload(data: bytes) -> bytes: ...
def decompress_payload(data: bytes) -> bytes: ...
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
    def put_with_ttl(self, key: bytes, value: bytes, ttl_secs: int) -> None: ...
    def get_key_ttl_secs(self, key: bytes) -> int | None: ...
    def batch_get(self, keys: Sequence[bytes]) -> dict[bytes, bytes]: ...
    def batch_put(self, pairs: Sequence[tuple[bytes, bytes]]) -> None: ...
    def batch_put_with_ttl(self, pairs: Sequence[tuple[bytes, bytes]], ttl_secs: int) -> None: ...
    def batch_delete(self, keys: Sequence[bytes]) -> None: ...
    def delete_range(
        self,
        start: bytes | None,
        end: bytes | None,
        *,
        include_start: bool = True,
        include_end: bool = False,
    ) -> None: ...
    def scan(
        self,
        start: bytes | None,
        end: bytes | None,
        *,
        include_start: bool = True,
        include_end: bool = False,
        reverse: bool = False,
        limit: int = 1024,
    ) -> list[tuple[bytes, bytes]]: ...
    def scan_keys(
        self,
        start: bytes | None,
        end: bytes | None,
        *,
        include_start: bool = True,
        include_end: bool = False,
        reverse: bool = False,
        limit: int = 1024,
    ) -> list[bytes]: ...
    def with_cf(self, cf: str) -> RawClient: ...
    def __repr__(self) -> str: ...
