"""Lightweight load test: N creators verifying at once, and the one-at-a-time queue.

    python evaluation/load_test.py prepare N          # per-creator copies of the footage
    python evaluation/load_test.py direct N           # N checks at once in ONE process (Streamlit sessions)
    python evaluation/load_test.py queue FIRST COUNT  # the worker: checks one after another, model loaded once
    python evaluation/load_test.py render             # one Smart Repair render (FFmpeg)

Each simulated creator has their own copy of the reel and a raw clip, so no
frame/OCR cache is shared between them (as with real, different uploads).
Writes JSON lines to outputs/load_test/results.jsonl.  Needs psutil (test-only).
"""
import json, os, shutil, sys, threading, time
from pathlib import Path
sys.path.insert(0, os.getcwd())
import psutil

ROOT = Path(os.environ.get("CUTGUARD_LOADTEST_DIR", Path.home() / "lt"))
OUT = Path("outputs/load_test"); OUT.mkdir(parents=True, exist_ok=True)
REEL = Path("storage/revision_eab9b70c25a48525.mov")
CLIPS = [Path("storage/original_1a53c5e027f2a41e.mov"), Path("storage/original_7eff754cdb7eaf19.mov")]
MEMORY_FLOOR_MB = 300        # stop before the machine itself runs out of memory


SHORT = os.environ.get("CUTGUARD_LOADTEST_SHORT") == "1"   # 3 s 4K excerpt + 1 raw clip (fits a 3-minute test window)


def creator_files(i: int) -> tuple[Path, list[Path]]:
    d = ROOT / (f"short_{i:02d}" if SHORT else f"creator_{i:02d}")
    if SHORT:
        return d / "reel.mov", [d / "raw_0.mov"]
    return d / "reel.mov", [d / f"raw_{n}.mov" for n in range(len(CLIPS))]


def prepare(n: int) -> None:
    import subprocess
    from recovery.clip_extractor import ffmpeg_executable
    for i in range(n):
        reel, raws = creator_files(i)
        reel.parent.mkdir(parents=True, exist_ok=True)
        if SHORT:
            if not reel.exists():
                subprocess.run([ffmpeg_executable(), "-y", "-v", "error", "-ss", "5.5", "-i", str(REEL), "-t", "3", "-c", "copy", str(reel)], check=True)
            if not raws[0].exists():
                shutil.copyfile(CLIPS[1], raws[0])
            continue
        for src, dst in [(REEL, reel), *zip(CLIPS, raws)]:
            if not dst.exists():
                shutil.copyfile(src, dst)
    print("prepared", n, "creators in", ROOT)


def requirements():
    from evaluation.recovery_eval import requirements as reqs
    return reqs("parsed")


class Sampler(threading.Thread):
    """Samples this process: CPU %, RSS, and machine available memory."""
    def __init__(self):
        super().__init__(daemon=True)
        self.proc, self.stop, self.samples, self.oom = psutil.Process(), False, [], False
        psutil.cpu_percent(None)
    def run(self):
        while not self.stop:
            rss = self.proc.memory_info().rss + sum(c.memory_info().rss for c in self.proc.children(recursive=True) if c.is_running())
            avail = psutil.virtual_memory().available
            self.samples.append((time.time(), psutil.cpu_percent(None), rss / 2**20, avail / 2**20))
            if avail / 2**20 < MEMORY_FLOOR_MB:
                self.oom = True
                record({"event": "memory_exhausted", "available_mb": round(avail / 2**20)})
                os._exit(3)
            time.sleep(0.5)
    def summary(self):
        cpu = [s[1] for s in self.samples]
        return {"cpu_avg_pct": round(sum(cpu) / max(1, len(cpu)), 1), "cpu_peak_pct": max(cpu, default=0),
                "peak_rss_mb": round(max((s[2] for s in self.samples), default=0)), "min_available_mb": round(min((s[3] for s in self.samples), default=0))}


def record(row: dict) -> None:
    with (OUT / "results.jsonl").open("a") as f:
        f.write(json.dumps({**row, "at": round(time.time(), 1)}) + "\n")


def disk_mb(path: Path) -> float:
    return round(sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) / 2**20, 1) if path.exists() else 0.0


def run_check(i: int, embedder=None) -> dict:
    from agents.coordinator import CutGuardCoordinator
    from video_engine.ocr import read_frames
    reel, raws = creator_files(i)
    t0 = time.time()
    try:
        run = CutGuardCoordinator(**({"embedder": embedder} if embedder else {})).analyze(raws, reel, requirements(), read_frames)
        ok, n = True, len(run.results)
    except Exception as exc:     # a failed job is a measurement, not a crash of the test
        ok, n = False, repr(exc)[:200]
    return {"creator": i, "ok": ok, "results": n, "seconds": round(time.time() - t0, 1)}


def direct(n: int) -> None:
    sampler = Sampler(); sampler.start()
    out, threads = [], []
    t0 = time.time()
    for i in range(n):
        th = threading.Thread(target=lambda i=i: out.append(run_check(i)), daemon=True)
        th.start(); threads.append(th)
    for th in threads:
        th.join(timeout=max(1, 165 - (time.time() - t0)))
    sampler.stop = True; time.sleep(0.6)
    unfinished = n - len(out)
    record({"mode": "direct", "creators": n, "wall_seconds": round(time.time() - t0, 1), "finished": len(out),
            "unfinished_at_165s": unfinished, "failed": sum(not r["ok"] for r in out),
            "job_seconds": sorted(r["seconds"] for r in out), **sampler.summary()})
    print(open(OUT / "results.jsonl").read().splitlines()[-1]); sys.stdout.flush(); os._exit(0)


def guarded(n: int) -> None:
    """N creators press "check" at the same moment; the app's guard runs them one at a time."""
    from product.guard import heavy_job_guard
    sampler = Sampler(); sampler.start()
    out, threads, waits = [], [], {}
    t0 = time.time()
    barrier = threading.Barrier(n)

    def creator(i):
        barrier.wait()
        asked = time.time()
        with heavy_job_guard().run(f"creator:{i}", lambda s: None):
            waits[i] = round(time.time() - asked, 1)
            out.append(run_check(i))          # a fresh model per check, exactly as in a Streamlit session
    for i in range(n):
        th = threading.Thread(target=creator, args=(i,), daemon=True); th.start(); threads.append(th)
    for th in threads:
        th.join(timeout=max(1, float(os.environ.get("CUTGUARD_LOADTEST_WINDOW", "150")) - (time.time() - t0)))
    sampler.stop = True; time.sleep(0.6)
    record({"mode": "guarded", "creators": n, "wall_seconds": round(time.time() - t0, 1), "finished": len(out),
            "failed": sum(not r["ok"] for r in out), "unfinished_in_window": n - len(out),
            "job_seconds": [r["seconds"] for r in out], "wait_seconds": [waits[k] for k in sorted(waits)], **sampler.summary()})
    print(open(OUT / "results.jsonl").read().splitlines()[-1]); sys.stdout.flush(); os._exit(0)


def queue(first: int, count: int) -> None:
    from video_engine.visual_embeddings import ClipRetriever
    sampler = Sampler(); sampler.start()
    t0 = time.time(); embedder = ClipRetriever(); load = round(time.time() - t0, 1)
    for i in range(first, first + count):
        if time.time() - t0 > 120:
            break
        r = run_check(i, embedder)
        record({"mode": "queue", "model_load_seconds": load, **r})
        print(r); sys.stdout.flush()
    sampler.stop = True; time.sleep(0.6)
    record({"mode": "queue_resources", **sampler.summary()})
    print(sampler.summary()); os._exit(0)


def render() -> None:
    from repair.assembler import Insertion, assemble, plan
    sampler = Sampler(); sampler.start()
    reel, raws = creator_files(0)
    t0 = time.time()
    out = assemble(plan(reel, [Insertion(str(raws[1]), 0.0, 2.0, 6.0, "strawberry"), Insertion(str(raws[0]), 3.6, 4.6, 9.0, "coffee")]),
                   ROOT / "render_test.mp4")
    sampler.stop = True; time.sleep(0.6)
    record({"mode": "render", "seconds": round(time.time() - t0, 1), "output_mb": round(out.stat().st_size / 2**20, 1), **sampler.summary()})
    print(open(OUT / "results.jsonl").read().splitlines()[-1])


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "prepare": prepare(int(sys.argv[2]))
    elif cmd == "direct": direct(int(sys.argv[2]))
    elif cmd == "guarded": guarded(int(sys.argv[2]))
    elif cmd == "queue": queue(int(sys.argv[2]), int(sys.argv[3]))
    elif cmd == "render": render()
    elif cmd == "disk": print({p.name: disk_mb(p) for p in sorted(ROOT.iterdir())}, "cache", disk_mb(Path(os.environ["CUTGUARD_CACHE_DIR"])))
