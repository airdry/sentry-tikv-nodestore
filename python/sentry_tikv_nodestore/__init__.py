"""Sentry NodeStorage backend for TiKV RawKV."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sentry_tikv_nodestore.exceptions import (
    TiKVConnectionError,
    TiKVError,
    TiKVServerError,
    TiKVTimeoutError,
)

if TYPE_CHECKING:
    from sentry_tikv_nodestore.raw_client import RawClient

__all__ = [
    "RawClient",
    "TiKVConnectionError",
    "TiKVError",
    "TiKVServerError",
    "TiKVTimeoutError",
]


def __getattr__(name: str) -> type[RawClient]:
    # `RawClient` wraps the compiled `_native` extension module, so it is
    # imported lazily: the pure-Python parts (the exception hierarchy) must
    # stay importable even where the extension is not built, e.g. under
    # `cargo test`.
    if name == "RawClient":
        from sentry_tikv_nodestore.raw_client import RawClient

        return RawClient
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
