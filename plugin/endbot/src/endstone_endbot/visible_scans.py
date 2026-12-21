"""FIFO, tick-sliced visible-block type scans for the plugin/endbotd link."""

from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field

from endbot_core.link import LinkError

# Endstone block reads measured about 1.5 microseconds each on BDS (terrain.py), so 2,000 reads
# are about 3 ms of block access before Python bookkeeping; one tick never carries more than that.
READS_PER_TICK = 2_000
# endbotd collects a scan within 3 seconds. Fifteen seconds leaves ample room while still dropping
# jobs whose caller disappeared without canceling them.
SCAN_EXPIRE_SECONDS = 15.0
QUEUED_SCANS_MAX = 8


@dataclass
class _Scan:
    scan_id: str
    reader: object | None
    total: int
    touched: float
    done: int = 0
    blocks: list[str] = field(default_factory=list)


class VisibleScanService:
    """One active visible-block scan, a bounded FIFO queue and expiring results.

    ``tick`` must run on the server thread: it is the only method that reads blocks. ``begin``,
    ``status`` and cancellation only move immutable state and are lock-protected, so a link-close
    callback can cancel everything even though link callbacks do not run on that thread. A scan's
    reader captures its dimension and scan origin at ``begin``; it never looks the Bot up again, so
    the Bot logging out mid-scan cannot break the job.
    """

    def __init__(
        self,
        *,
        budget: int = READS_PER_TICK,
        expire_seconds: float = SCAN_EXPIRE_SECONDS,
        queue_limit: int = QUEUED_SCANS_MAX,
        clock=time.monotonic,
    ) -> None:
        if type(budget) is not int or budget < 1:
            raise ValueError("budget must be a positive integer")
        if type(queue_limit) is not int or queue_limit < 0:
            raise ValueError("queue_limit must be a non-negative integer")
        self._budget = budget
        self._expire_seconds = float(expire_seconds)
        self._queue_limit = queue_limit
        self._clock = clock
        self._lock = threading.Lock()
        self._active: _Scan | None = None
        self._queued: deque[_Scan] = deque()
        self._completed: dict[str, _Scan] = {}

    def begin(self, reader) -> dict:
        """Queue one reader and return its opaque id and scan-order cell count."""
        scan = _Scan(uuid.uuid4().hex, reader, reader.total, self._clock())
        with self._lock:
            self._expire_locked(self._clock())
            # Cancellation can leave the active slot empty before a tick. Fill it from the FIFO first,
            # so a new scan never overtakes one that was already waiting.
            if self._active is None and self._queued:
                self._active = self._queued.popleft()
            if self._active is None:
                self._active = scan
            else:
                if len(self._queued) >= self._queue_limit:
                    raise LinkError("busy", "too many visible-block scans are queued")
                self._queued.append(scan)
        return {"scanId": scan.scan_id, "total": scan.total}

    def tick(self) -> None:
        """Advance scans by at most this service's block-read budget for one server tick."""
        remaining = self._budget
        with self._lock:
            self._expire_locked(self._clock())
        while remaining > 0:
            with self._lock:
                if self._active is None:
                    if not self._queued:
                        return
                    self._active = self._queued.popleft()
                scan = self._active
            try:
                report = scan.reader.read(remaining)
            except Exception:
                with self._lock:
                    if self._active is scan:
                        self._active = None
                raise
            reads = max(0, min(remaining, int(report["reads"])))
            remaining -= reads
            with self._lock:
                # Cancellation while the slice ran discards that slice's completion. The reader never
                # runs again, and a replacement waits for the next tick rather than racing this one.
                if self._active is not scan:
                    return
                scan.done = int(report["done"])
                scan.blocks = list(report["blocks"])
                if report["complete"]:
                    scan.touched = self._clock()
                    scan.reader = None  # the finished type list is enough; drop the scan's block cache
                    self._completed[scan.scan_id] = scan
                    self._active = None
                elif reads == 0:
                    return  # defensive: a reader that made no progress must not spin this tick
                else:
                    return

    def status(self, scan_id: str) -> dict:
        """Report a scan with its nearest-first partial or finished block type list."""
        scan_id = self._scan_id(scan_id)
        with self._lock:
            self._expire_locked(self._clock())
            if self._active is not None and self._active.scan_id == scan_id:
                scan = self._active
                scan.touched = self._clock()
                return self._report(scan, "reading")
            queued = next((scan for scan in self._queued if scan.scan_id == scan_id), None)
            if queued is not None:
                queued.touched = self._clock()
                return self._report(queued, "queued")
            completed = self._completed.get(scan_id)
            if completed is None:
                return {"scanId": scan_id, "state": "not_found", "done": 0, "total": 0,
                        "complete": False, "blocks": []}
            completed.touched = self._clock()
            return self._report(completed, "complete")

    def cancel(self, scan_id: str) -> bool:
        """Cancel a queued, active or completed scan; False when its id is unknown."""
        scan_id = self._scan_id(scan_id)
        with self._lock:
            if self._active is not None and self._active.scan_id == scan_id:
                self._active = None
                return True
            for scan in tuple(self._queued):
                if scan.scan_id == scan_id:
                    self._queued.remove(scan)
                    return True
            return self._completed.pop(scan_id, None) is not None

    def cancel_all(self) -> int:
        """Cancel every scan; returns how many entries were dropped."""
        with self._lock:
            count = len(self._queued) + len(self._completed) + (self._active is not None)
            self._active = None
            self._queued.clear()
            self._completed.clear()
            return count

    @staticmethod
    def _report(scan: _Scan, state: str) -> dict:
        return {"scanId": scan.scan_id, "state": state, "done": scan.done, "total": scan.total,
                "complete": state == "complete", "blocks": list(scan.blocks)}

    def _expire_locked(self, now: float) -> None:
        if self._active is not None and now - self._active.touched >= self._expire_seconds:
            self._active = None
        for scan in tuple(self._queued):
            if now - scan.touched >= self._expire_seconds:
                self._queued.remove(scan)
        for scan_id, scan in tuple(self._completed.items()):
            if now - scan.touched >= self._expire_seconds:
                del self._completed[scan_id]

    @staticmethod
    def _scan_id(scan_id: object) -> str:
        if not isinstance(scan_id, str) or not scan_id:
            raise ValueError("scanId must be a non-empty string")
        return scan_id


__all__ = [
    "QUEUED_SCANS_MAX",
    "READS_PER_TICK",
    "SCAN_EXPIRE_SECONDS",
    "VisibleScanService",
]
