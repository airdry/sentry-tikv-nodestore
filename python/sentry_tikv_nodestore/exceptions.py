"""Typed exceptions raised by the TiKV client.

The classes are implemented in Rust; this module re-exports them so that
`sentry_tikv_nodestore.exceptions` is the single import point for error handling.
"""

from sentry_tikv_nodestore._native import (
    TiKVConnectionError,
    TiKVError,
    TiKVServerError,
    TiKVTimeoutError,
)

__all__ = [
    "TiKVConnectionError",
    "TiKVError",
    "TiKVServerError",
    "TiKVTimeoutError",
]
