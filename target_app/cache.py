"""Thread-safe exact-match TTL + bounded LRU cache for target_app."""

from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


def normalize_question_key(question: str) -> str:
    """Return a deterministic SHA-256 key for a normalized question."""
    normalized = " ".join(question.strip().lower().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CacheEntry:
    """Cached response payload with expiration timestamp."""

    answer: str
    sources: tuple[str, ...]
    expires_at: float


class ExactMatchCache:
    """Bounded exact-match cache with TTL and atomic config rebuild support."""

    def __init__(
        self,
        *,
        ttl_s: int = 60,
        max_entries: int = 256,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_s = max(1, int(ttl_s))
        self._max_entries = max(1, int(max_entries))
        self._clock_fn = clock_fn
        self._lock = threading.RLock()
        self._store: OrderedDict[str, CacheEntry] = OrderedDict()
        self._hits = 0
        self._misses = 0
        self._evictions = 0

    def get(self, question: str) -> CacheEntry | None:
        key = normalize_question_key(question)
        now = self._clock_fn()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self._misses += 1
                return None
            if now >= entry.expires_at:
                del self._store[key]
                self._misses += 1
                return None
            self._store.move_to_end(key)
            self._hits += 1
            return entry

    def put(self, question: str, answer: str, sources: tuple[str, ...]) -> None:
        key = normalize_question_key(question)
        expires_at = self._clock_fn() + self._ttl_s
        with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
            self._store[key] = CacheEntry(
                answer=answer,
                sources=sources,
                expires_at=expires_at,
            )
            while len(self._store) > self._max_entries:
                self._store.popitem(last=False)
                self._evictions += 1

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "hits": self._hits,
                "misses": self._misses,
                "entries": len(self._store),
                "max_entries": self._max_entries,
                "ttl_s": self._ttl_s,
                "evictions": self._evictions,
            }
