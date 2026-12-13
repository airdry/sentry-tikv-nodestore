"""Typed exceptions raised by the TiKV client.

The native module imports these classes once and raises them for every failure,
so `sentry_tikv_nodestore.exceptions` is the single place the hierarchy is defined.
"""


class TiKVError(Exception):
    """Base class for every error raised by the TiKV client."""


class TiKVTimeoutError(TiKVError):
    """A request did not complete within the configured timeout."""


class TiKVConnectionError(TiKVError):
    """A PD or TiKV endpoint could not be reached over the network."""


class TiKVServerError(TiKVError):
    """TiKV or PD rejected a request that was delivered successfully."""


__all__ = [
    "TiKVConnectionError",
    "TiKVError",
    "TiKVServerError",
    "TiKVTimeoutError",
]
