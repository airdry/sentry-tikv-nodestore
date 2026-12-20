"""In-memory stand-in for `RawClient`, honouring the same RawKV contract.

Downstream layers (the nodestore backend) are tested against this double so
their suites run without a live TiKV cluster. It is deliberately a drop-in
replacement for the *Python* `RawClient`, not for the native extension.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from sentry_tikv_nodestore.exceptions import TiKVError

COLUMN_FAMILIES = frozenset({"default", "write", "lock"})


@dataclass
class _Entry:
    value: bytes
    expires_at: float | None


@dataclass
class _Store:
    """Shared by every column-family view of one fake client."""

    entries: dict[str, dict[bytes, _Entry]] = field(default_factory=dict)


class FakeRawClient:
    """Synchronous RawKV client backed by an in-memory store.

    Args:
        clock: Returns the current time in seconds; inject it to make TTL
            expiry deterministic.
    """

    __slots__ = ("_cf", "_clock", "_store")

    def __init__(self, *, clock: Callable[[], float] = lambda: 0.0) -> None:
        self._store = _Store()
        self._clock = clock
        self._cf = "default"

    # --- point operations -------------------------------------------------

    def get(self, key: bytes) -> bytes | None:
        """Return the value stored under `key`, or `None` when it is absent or expired."""
        entry = self._live(key)
        return None if entry is None else entry.value

    def put(self, key: bytes, value: bytes) -> None:
        """Store `value` under `key`, replacing any previous value."""
        self._entries()[key] = _Entry(value, None)

    def put_with_ttl(self, key: bytes, value: bytes, ttl_secs: int) -> None:
        """Store `value` under `key`, expiring it after `ttl_secs` seconds."""
        self._entries()[key] = _Entry(value, self._clock() + ttl_secs)

    def get_key_ttl_secs(self, key: bytes) -> int | None:
        """Return the remaining lifetime of `key` in seconds, or `None` when it is absent."""
        entry = self._live(key)
        if entry is None or entry.expires_at is None:
            return None
        return int(entry.expires_at - self._clock())

    def delete(self, key: bytes) -> None:
        """Remove `key`; deleting an absent key is a no-op."""
        self._entries().pop(key, None)

    # --- batch operations -------------------------------------------------

    def batch_get(self, keys: Sequence[bytes]) -> dict[bytes, bytes]:
        """Return the values of `keys` that exist, keyed by key; absent keys are omitted."""
        found = {key: value for key in keys if (value := self.get(key)) is not None}
        return found

    def batch_put(self, pairs: Sequence[tuple[bytes, bytes]]) -> None:
        """Store every `(key, value)` pair, replacing any previous values."""
        for key, value in pairs:
            self.put(key, value)

    def batch_put_with_ttl(self, pairs: Sequence[tuple[bytes, bytes]], ttl_secs: int) -> None:
        """Store every `(key, value)` pair with the same expiry of `ttl_secs` seconds."""
        for key, value in pairs:
            self.put_with_ttl(key, value, ttl_secs)

    def batch_delete(self, keys: Sequence[bytes]) -> None:
        """Remove every key in `keys`; absent keys are ignored."""
        for key in keys:
            self.delete(key)

    def delete_range(
        self,
        start: bytes | None,
        end: bytes | None,
        *,
        include_start: bool = True,
        include_end: bool = False,
    ) -> None:
        """Remove every key in `[start, end)`; `None` leaves that side unbounded."""
        for key in self._keys_in(start, end, include_start, include_end):
            self.delete(key)

    # --- scans ------------------------------------------------------------

    def scan(
        self,
        start: bytes | None,
        end: bytes | None,
        *,
        include_start: bool = True,
        include_end: bool = False,
        reverse: bool = False,
        limit: int = 1024,
    ) -> list[tuple[bytes, bytes]]:
        """Return up to `limit` `(key, value)` pairs in `[start, end)`, ordered by key."""
        keys = self._keys_in(start, end, include_start, include_end, reverse, limit)
        return [(key, self._entries()[key].value) for key in keys]

    def scan_keys(
        self,
        start: bytes | None,
        end: bytes | None,
        *,
        include_start: bool = True,
        include_end: bool = False,
        reverse: bool = False,
        limit: int = 1024,
    ) -> list[bytes]:
        """Return up to `limit` keys in `[start, end)`, ordered by key."""
        return self._keys_in(start, end, include_start, include_end, reverse, limit)

    # --- column families --------------------------------------------------

    def with_cf(self, cf: str) -> FakeRawClient:
        """Return a client bound to column family `cf` (`default`, `write` or `lock`)."""
        if cf not in COLUMN_FAMILIES:
            raise TiKVError(f"unknown column family {cf!r}")
        view = FakeRawClient(clock=self._clock)
        view._store = self._store
        view._cf = cf
        return view

    # --- internals --------------------------------------------------------

    def _entries(self) -> dict[bytes, _Entry]:
        return self._store.entries.setdefault(self._cf, {})

    def _live(self, key: bytes) -> _Entry | None:
        entry = self._entries().get(key)
        if entry is None:
            return None
        if entry.expires_at is not None and entry.expires_at <= self._clock():
            self.delete(key)
            return None
        return entry

    def _keys_in(
        self,
        start: bytes | None,
        end: bytes | None,
        include_start: bool,
        include_end: bool,
        reverse: bool = False,
        limit: int | None = None,
    ) -> list[bytes]:
        if reverse and end is None:
            raise TiKVError("reverse scan requires an explicit `end` key")
        keys = sorted(key for key in list(self._entries()) if self._live(key) is not None)
        if start is not None:
            keys = [key for key in keys if key > start or (include_start and key == start)]
        if end is not None:
            keys = [key for key in keys if key < end or (include_end and key == end)]
        if reverse:
            keys.reverse()
        return keys if limit is None else keys[:limit]
