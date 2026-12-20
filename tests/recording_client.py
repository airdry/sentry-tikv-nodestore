"""Call-recording and failure-injecting wrapper around a RawClient double.

The backend depends only on the six-operation ``RawKVClient`` protocol, so
this wrapper counts the round-trips it issues (one batched request vs. a
per-ID loop) and can fail any operation on demand to prove fail-fast error
propagation.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Any


class RecordingRawClient:
    """Delegates to an inner client double, recording every call."""

    __slots__ = ("counts", "failures", "inner")

    def __init__(self, inner: object) -> None:
        """Wrap `inner`, which provides the RawKV operations."""
        self.inner = inner
        self.counts: Counter[str] = Counter()
        self.failures: dict[str, Exception] = {}

    def _call(self, name: str, *args: object) -> Any:
        self.counts[name] += 1
        if (failure := self.failures.get(name)) is not None:
            raise failure
        return getattr(self.inner, name)(*args)

    def get(self, key: bytes) -> bytes | None:
        """Return the value stored under `key`, or `None` when it is absent."""
        return self._call("get", key)

    def batch_get(self, keys: Sequence[bytes]) -> dict[bytes, bytes]:
        """Return the values of `keys` that exist, keyed by key."""
        return self._call("batch_get", keys)

    def put(self, key: bytes, value: bytes) -> None:
        """Store `value` under `key`."""
        self._call("put", key, value)

    def put_with_ttl(self, key: bytes, value: bytes, ttl_secs: int) -> None:
        """Store `value` under `key`, expiring it after `ttl_secs` seconds."""
        self._call("put_with_ttl", key, value, ttl_secs)

    def delete(self, key: bytes) -> None:
        """Remove `key`; deleting an absent key is a no-op."""
        self._call("delete", key)

    def batch_delete(self, keys: Sequence[bytes]) -> None:
        """Remove every key in `keys`; absent keys are ignored."""
        self._call("batch_delete", keys)
