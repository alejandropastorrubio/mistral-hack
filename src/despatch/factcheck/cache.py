"""A byte-bounded LRU mapping, so fetched pages can never grow past a fixed share of the instance's RAM."""

from __future__ import annotations

import logging
import sys
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterator, MutableMapping
from typing import Any

logger = logging.getLogger("despatch.factcheck")
ENTRY_OVERHEAD = 200  # key tuple, OrderedDict slot, size and expiry bookkeeping
_MAX_DEPTH = 6


def sizeof(value: Any, _seen: set[int] | None = None, _depth: int = 0) -> int:
    """Bytes a value holds, counting containers' contents.

    `sys.getsizeof` charges a str by CPython's own 1/2/4-byte-per-character storage, so non-Latin text
    (Cyrillic, CJK, emoji) costs what it really costs rather than its character count.
    """
    seen = _seen if _seen is not None else set()
    if id(value) in seen:
        return 0
    seen.add(id(value))
    size = sys.getsizeof(value)
    if _depth >= _MAX_DEPTH or isinstance(value, (str, bytes, bytearray, int, float, bool)) or value is None:
        return size
    if isinstance(value, dict):
        for key, item in value.items():
            size += sizeof(key, seen, _depth + 1) + sizeof(item, seen, _depth + 1)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            size += sizeof(item, seen, _depth + 1)
    return size


class ByteLRU(MutableMapping):
    """LRU mapping capped by total bytes, with an optional TTL; least recently used entries go first.

    A `MutableMapping`, so `unittest.mock.patch.dict` and ordinary dict code keep working. An entry larger than
    the whole budget is not stored at all.
    """

    def __init__(self, max_bytes: int, ttl_s: float | None = None, *, overhead: int = ENTRY_OVERHEAD,
                 clock: Callable[[], float] = time.monotonic):
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        if ttl_s is not None and ttl_s <= 0:
            raise ValueError("ttl_s must be positive or None")
        if overhead < 0:
            raise ValueError("overhead must not be negative")
        self.max_bytes = int(max_bytes)
        self.ttl_s = ttl_s
        self.overhead = overhead
        self._clock = clock
        self._data: OrderedDict[Hashable, tuple[Any, int, float | None]] = OrderedDict()
        self.total_bytes = 0

    def _expired(self, expires: float | None) -> bool:
        return expires is not None and expires <= self._clock()

    def _drop(self, key: Hashable) -> None:
        _, size, _ = self._data.pop(key)
        self.total_bytes -= size

    def __getitem__(self, key: Hashable) -> Any:
        value, _, expires = self._data[key]
        if self._expired(expires):
            self._drop(key)
            raise KeyError(key)
        self._data.move_to_end(key)
        return value

    def __setitem__(self, key: Hashable, value: Any) -> None:
        size = sizeof(key) + sizeof(value) + self.overhead
        if key in self._data:
            self._drop(key)
        if size > self.max_bytes:
            logger.info("Cache entry of %d bytes exceeds the %d-byte budget; not cached", size, self.max_bytes)
            return
        expires = self._clock() + self.ttl_s if self.ttl_s is not None else None
        self._data[key] = (value, size, expires)
        self.total_bytes += size
        while self.total_bytes > self.max_bytes:
            self._drop(next(iter(self._data)))

    def __delitem__(self, key: Hashable) -> None:
        self._drop(key)

    def _purge(self) -> None:
        for key in [key for key, (_, _, expires) in self._data.items() if self._expired(expires)]:
            self._drop(key)

    def __iter__(self) -> Iterator[Hashable]:
        self._purge()
        return iter(list(self._data))

    def __len__(self) -> int:
        self._purge()
        return len(self._data)

    def __contains__(self, key: object) -> bool:
        entry = self._data.get(key)
        if entry is None:
            return False
        if self._expired(entry[2]):
            self._drop(key)
            return False
        return True

    def clear(self) -> None:
        self._data.clear()
        self.total_bytes = 0

    def copy(self) -> dict:
        """A plain-dict snapshot of live entries (what `patch.dict` saves and restores)."""
        self._purge()
        return {key: value for key, (value, _, _) in self._data.items()}

    def __repr__(self) -> str:
        return f"ByteLRU(entries={len(self._data)}, bytes={self.total_bytes}, max_bytes={self.max_bytes})"
