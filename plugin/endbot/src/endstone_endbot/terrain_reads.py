"""FIFO, tick-sliced terrain snapshot reads for the plugin/endbotd link."""

from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass

from endbot_core.link import LinkError
from endbot_core.terrain_wire import encode_snapshot

from endstone_endbot.terrain import TerrainReader

READS_PER_TICK = 4_096
READ_TIMEOUT_TICKS = 300
QUEUED_READS_MAX = 8
SNAPSHOT_SECONDS = 30.0


@dataclass
class _Read:
    read_id: str
    reader: TerrainReader
    done: int = 0
    ticks: int = 0
    snapshot: dict | None = None


class TerrainReadService:
    """One active terrain reader, a bounded FIFO queue and expiring completed snapshots.

    ``tick`` must run on the server thread: it is the only method that reads blocks. ``begin``,
    ``status`` and cancellation only move immutable state and are lock-protected, so a link-close
    callback can cancel everything even though link callbacks do not run on that thread. The timeout
    counts active reading ticks; FIFO waiting does not consume it.
    """

    def __init__(
        self,
        *,
        budget: int = READS_PER_TICK,
        timeout_ticks: int = READ_TIMEOUT_TICKS,
        queue_limit: int = QUEUED_READS_MAX,
        snapshot_seconds: float = SNAPSHOT_SECONDS,
        clock=time.monotonic,
    ) -> None:
        if type(budget) is not int or budget < 1:
            raise ValueError("budget must be a positive integer")
        if type(timeout_ticks) is not int or timeout_ticks < 1:
            raise ValueError("timeout_ticks must be a positive integer")
        if type(queue_limit) is not int or queue_limit < 0:
            raise ValueError("queue_limit must be a non-negative integer")
        self._budget = budget
        self._timeout_ticks = timeout_ticks
        self._queue_limit = queue_limit
        self._snapshot_seconds = float(snapshot_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._active: _Read | None = None
        self._queued: deque[_Read] = deque()
        self._completed: dict[str, tuple[_Read, float]] = {}

    def begin(self, dimension, origin, size) -> dict:
        """Queue a reader and return its opaque id and clipped cell count."""
        reader = TerrainReader(dimension, origin, size)
        read = _Read(uuid.uuid4().hex, reader)
        with self._lock:
            self._expire_locked(self._clock())
            # A read that finished or was canceled leaves the slot empty until the next tick; the oldest
            # queued read takes it first, so a new read never overtakes one that was already waiting.
            if self._active is None and self._queued:
                self._active = self._queued.popleft()
            if self._active is None:
                self._active = read
            else:
                if len(self._queued) >= self._queue_limit:
                    raise LinkError("busy", "too many terrain reads are queued")
                self._queued.append(read)
        return {"readId": read.read_id, "total": reader.total}

    def tick(self) -> None:
        """Advance active readers by at most this service's block-read budget."""
        remaining = self._budget
        with self._lock:
            self._expire_locked(self._clock())
        while remaining > 0:
            with self._lock:
                if self._active is None:
                    if not self._queued:
                        return
                    self._active = self._queued.popleft()
                read = self._active
                read.ticks += 1
            try:
                report = read.reader.read(remaining)
            except Exception:
                with self._lock:
                    if self._active is read:
                        self._active = None
                raise
            reads = max(0, min(remaining, int(report["reads"])))
            remaining -= reads
            with self._lock:
                # Cancellation while the slice ran discards that slice's completion. The reader never
                # runs again, and a replacement waits for the next tick rather than racing this one.
                if self._active is not read:
                    return
                read.done = int(report["done"])
                if report["complete"]:
                    read.snapshot = encode_snapshot(report["snapshot"])
                    self._completed[read.read_id] = (read, self._clock())
                    self._active = None
                elif read.ticks >= self._timeout_ticks:
                    self._active = None  # timed out; its id now reports not_found
                else:
                    return

    def status(self, read_id: str, snapshot: bool = False) -> dict:
        """Report one read; asking for its snapshot collects it exactly once."""
        read_id = self._read_id(read_id)
        if type(snapshot) is not bool:
            raise ValueError("snapshot must be a boolean")
        with self._lock:
            self._expire_locked(self._clock())
            if self._active is not None and self._active.read_id == read_id:
                active = self._active
                return {"readId": read_id, "state": "reading", "done": active.done, "total": active.reader.total}
            queued = next((read for read in self._queued if read.read_id == read_id), None)
            if queued is not None:
                return {"readId": read_id, "state": "queued", "done": 0, "total": queued.reader.total}
            completed = self._completed.get(read_id)
            if completed is None:
                return {"readId": read_id, "state": "not_found", "done": 0, "total": 0}
            read, _ = completed
            result = {"readId": read_id, "state": "complete", "done": read.reader.total, "total": read.reader.total}
            if snapshot:
                result["snapshot"] = dict(read.snapshot)
                del self._completed[read_id]
            return result

    def cancel(self, read_id: str) -> bool:
        """Cancel a queued, active or completed read; False when its id is unknown."""
        read_id = self._read_id(read_id)
        with self._lock:
            if self._active is not None and self._active.read_id == read_id:
                self._active = None
                return True
            for read in tuple(self._queued):
                if read.read_id == read_id:
                    self._queued.remove(read)
                    return True
            return self._completed.pop(read_id, None) is not None

    def cancel_all(self) -> int:
        """Cancel every read; returns how many entries were dropped."""
        with self._lock:
            count = len(self._queued) + len(self._completed) + (self._active is not None)
            self._active = None
            self._queued.clear()
            self._completed.clear()
            return count

    def _expire_locked(self, now: float) -> None:
        expired = [read_id for read_id, (_, completed_at) in self._completed.items()
                   if now - completed_at >= self._snapshot_seconds]
        for read_id in expired:
            del self._completed[read_id]

    @staticmethod
    def _read_id(read_id: object) -> str:
        if not isinstance(read_id, str) or not read_id:
            raise ValueError("readId must be a non-empty string")
        return read_id


__all__ = [
    "QUEUED_READS_MAX",
    "READS_PER_TICK",
    "READ_TIMEOUT_TICKS",
    "SNAPSHOT_SECONDS",
    "TerrainReadService",
]
