"""One resource-intensive job at a time, across every creator session.

Why: a CutGuard check (CLIP + EasyOCR + FFmpeg on 4K video) needs ~2.3 GB RAM
and ~90 % of 4 CPU cores.  Measured: three simultaneous in-session checks
exhausted a 4 GB machine in ~20 s, which restarts the app for everyone
(docs/SCALABILITY.md).  The guard turns "crash" into "wait your turn".

* Exclusivity: an OS file lock (``fcntl.flock``) on a lock file.  It works across
  threads (Streamlit sessions) *and* processes (a worker on the same host), and
  the OS releases it if the process dies.
* Release: ``try/finally`` releases on completion, failure and cancellation
  (Streamlit stops a run by raising a ``BaseException`` from the next UI call,
  e.g. after a disconnect or a rerun).  A creator who leaves while waiting stops
  waiting the same way.
* No duplicates: one job per creator at a time; a second request from the same
  creator (another tab, double click) is refused with a clear message.  Entries
  of threads that no longer exist are treated as gone.
"""
from __future__ import annotations

import fcntl
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator


class AlreadyRunning(Exception):
    """This creator already has a job running or waiting."""


class StillBusy(Exception):
    """Waited too long for the machine to become free."""


class HeavyJobGuard:
    def __init__(self, lock_path: str | Path, poll_seconds: float = 1.0, timeout_seconds: float = 30 * 60):
        self.lock_path = Path(lock_path)
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self.poll_seconds, self.timeout_seconds = poll_seconds, timeout_seconds
        self._owners: dict[str, int] = {}          # owner -> thread ident holding or waiting
        self._mutex = threading.Lock()
        self._active: str | None = None

    # -- bookkeeping ----------------------------------------------------------
    def _claim_owner(self, owner: str) -> None:
        alive = {t.ident for t in threading.enumerate()}
        with self._mutex:
            ident = self._owners.get(owner)
            if ident is not None and ident in alive and ident != threading.get_ident():
                raise AlreadyRunning(owner)
            self._owners[owner] = threading.get_ident()

    def _release_owner(self, owner: str) -> None:
        with self._mutex:
            if self._owners.get(owner) == threading.get_ident():
                del self._owners[owner]

    def busy(self) -> bool:
        return self._active is not None

    def waiting(self) -> int:
        alive = {t.ident for t in threading.enumerate()}
        with self._mutex:
            return sum(1 for ident in self._owners.values() if ident in alive) - (1 if self._active else 0)

    # -- the guard ------------------------------------------------------------
    @contextmanager
    def run(self, owner: str, on_wait: Callable[[float], None] | None = None) -> Iterator[None]:
        """Hold the machine for one heavy job.  ``on_wait(seconds_waited)`` is called while queued."""
        self._claim_owner(owner)
        handle = None
        try:
            handle = open(self.lock_path, "a+")
            started = time.monotonic()
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    waited = time.monotonic() - started
                    if waited > self.timeout_seconds:
                        raise StillBusy(owner)
                    if on_wait:
                        on_wait(waited)          # a UI update: raises if the creator has gone
                    time.sleep(self.poll_seconds)
            self._active = owner
            try:
                yield
            finally:
                self._active = None
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            if handle is not None:
                handle.close()
            self._release_owner(owner)


_GUARD: HeavyJobGuard | None = None


def heavy_job_guard() -> HeavyJobGuard:
    """The single guard shared by every session of this process."""
    global _GUARD
    if _GUARD is None:
        import tempfile
        # Not under config.CACHE: clearing analysis files must never delete a held lock.
        _GUARD = HeavyJobGuard(Path(os.getenv("CUTGUARD_LOCK_DIR", Path(tempfile.gettempdir()) / "cutguard-locks")) / "heavy_job.lock")
    return _GUARD
