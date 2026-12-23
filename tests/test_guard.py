"""The heavy-job guard: one resource-intensive job at a time, released on every exit path."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

import pytest

from product.guard import AlreadyRunning, HeavyJobGuard, StillBusy


class Gone(BaseException):
    """What Streamlit raises in a script thread when the session stops (rerun / disconnect)."""


def simultaneous(guard, n, job_seconds=0.05):
    active, peak, done, waited = [0], [0], [], {}
    lock, barrier = threading.Lock(), threading.Barrier(n)

    def creator(i):
        barrier.wait()
        with guard.run(f"creator:{i}", lambda s, i=i: waited.__setitem__(i, s)):
            with lock:
                active[0] += 1; peak[0] = max(peak[0], active[0])
            time.sleep(job_seconds)
            with lock:
                active[0] -= 1
        done.append(i)

    threads = [threading.Thread(target=creator, args=(i,)) for i in range(n)]
    [t.start() for t in threads]; [t.join() for t in threads]
    return peak[0], sorted(done), waited


@pytest.mark.parametrize("n", [3, 5, 10])
def test_simultaneous_creators_run_one_at_a_time_and_all_finish(tmp_path, n):
    guard = HeavyJobGuard(tmp_path / "job.lock", poll_seconds=0.01)
    peak, done, waited = simultaneous(guard, n)
    assert peak == 1                       # never two heavy jobs at once
    assert done == list(range(n))          # nobody is lost
    assert len(waited) == n - 1            # everyone but the first was told to wait
    assert not guard.busy() and guard.waiting() == 0


def test_released_after_failure_and_after_cancellation(tmp_path):
    guard = HeavyJobGuard(tmp_path / "job.lock", poll_seconds=0.01)
    with pytest.raises(RuntimeError):
        with guard.run("a"):
            raise RuntimeError("ffmpeg failed")
    with pytest.raises(Gone):
        with guard.run("a"):
            raise Gone()                   # the creator pressed another button or closed the tab mid-job
    with guard.run("b"):                   # free again, immediately
        pass


def test_a_creator_who_leaves_while_waiting_never_takes_the_machine(tmp_path):
    guard = HeavyJobGuard(tmp_path / "job.lock", poll_seconds=0.01)
    holding = threading.Event(); release = threading.Event()

    def busy():
        with guard.run("first"):
            holding.set(); release.wait(2)
    t = threading.Thread(target=busy); t.start(); holding.wait(2)

    def leave(_seconds):
        raise Gone()
    with pytest.raises(Gone):
        with guard.run("second", leave):
            pytest.fail("must not run")
    release.set(); t.join()
    with guard.run("second"):              # can come back later
        pass


def test_the_same_creator_cannot_start_a_second_job(tmp_path):
    guard = HeavyJobGuard(tmp_path / "job.lock", poll_seconds=0.01)
    holding = threading.Event(); release = threading.Event()

    def first():
        with guard.run("creator:1"):
            holding.set(); release.wait(2)
    t = threading.Thread(target=first); t.start(); holding.wait(2)
    with pytest.raises(AlreadyRunning):
        with guard.run("creator:1"):
            pass
    with guard.run("creator:2", lambda s: release.set()):   # another creator just waits its turn
        pass
    t.join()
    with guard.run("creator:1"):
        pass


def test_a_job_whose_thread_died_does_not_block_its_creator(tmp_path):
    guard = HeavyJobGuard(tmp_path / "job.lock", poll_seconds=0.01)
    guard._owners["creator:1"] = 999_999_999          # an ident no live thread has
    with guard.run("creator:1"):
        pass


def test_waiting_times_out_with_a_clear_error(tmp_path):
    guard = HeavyJobGuard(tmp_path / "job.lock", poll_seconds=0.01, timeout_seconds=0.1)
    holding = threading.Event(); release = threading.Event()

    def busy():
        with guard.run("first"):
            holding.set(); release.wait(2)
    t = threading.Thread(target=busy); t.start(); holding.wait(2)
    with pytest.raises(StillBusy):
        with guard.run("second"):
            pass
    release.set(); t.join()


def test_another_process_holds_the_machine_and_a_crash_frees_it(tmp_path):
    """The lock also covers a worker process on the same host, and the OS frees it if that process dies."""
    lock = tmp_path / "job.lock"
    holder = subprocess.Popen([sys.executable, "-c", (
        "import fcntl,sys,time; f=open(sys.argv[1],'a+'); fcntl.flock(f.fileno(), fcntl.LOCK_EX); "
        "print('held', flush=True); time.sleep(30)"), str(lock)], stdout=subprocess.PIPE, text=True)
    assert holder.stdout.readline().strip() == "held"
    guard = HeavyJobGuard(lock, poll_seconds=0.01, timeout_seconds=0.3)
    with pytest.raises(StillBusy):
        with guard.run("app"):
            pass
    holder.kill(); holder.wait()          # the worker crashed
    guard.timeout_seconds = 5
    with guard.run("app"):
        pass
