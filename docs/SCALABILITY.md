# Scalability assessment (12 Dec 2026)

A lightweight, measured assessment before the free private beta. Nothing was
redesigned and no paid service was used.

## How it was tested

| | |
|---|---|
| **Machine** | Linux VM on the creator's Mac: 4 vCPU, 4 GB RAM, CPU only. That is close to the free hosts below in RAM, and has more CPU than they do. |
| **Workload per creator** | One real check of the café reel (18.2 s, 2160×3840 HEVC/H.264) plus 2 raw clips, against the real 10-item checklist (7 visual/text + 3 technical). |
| **Isolation between creators** | Every simulated creator had **their own copy** of the footage and a fresh cache, so nothing was shared through caches. |
| **Tooling** | `evaluation/load_test.py`, using psutil sampling every 0.5 s, plus a memory watchdog that stops a run before the machine itself runs out of memory. |
| **Database** | `evaluation/db_concurrency.py` on a disposable PostgreSQL 16 with the real migrations 001–004 and Supabase's `authenticated` / `service_role` roles. **The live Supabase project was not touched.** |

## 1. Today's default: every check runs inside the creator's Streamlit session

The deployed workflow does **not** use the background queue yet:
* `CUTGUARD_ASYNC_JOBS` is not set, so it defaults to `0`.
* Smart Repair (render + re-check) **always** runs in the session, even with the queue on.

| Creators checking at the same moment | Outcome | Time | CPU (4 cores) | Peak RAM | Free RAM |
|---|---|---|---|---|---|
| 1 | ✅ finished | **121 s** | 89% avg | 2.26 GB | 1.9 GB |
| 2 | ⚠️ survived, but neither finished within 166 s (shared CPU) | ~2× slower | 93% | 3.06 GB | 0.69 GB |
| 3 | ❌ machine ran out of memory after ~20 s (watchdog stop) | – | – | – | 0.28 GB |
| 5 | ❌ out of memory after ~20 s | – | – | – | 0.22 GB |
| 10 | ❌ out of memory after ~40 s | – | – | – | 0.30 GB |

**Why it fails.** Each in-session check loads its own copy of CLIP and EasyOCR,
so memory grows by about 1–2 GB per simultaneous check. On a real host, running
out of memory kills the whole Streamlit process, so **every** signed-in creator
loses their session, not just the extra one.

## 2. The background queue (one worker, model loaded once)

Measured: 6 consecutive cold checks of 6 different creators.

| Job | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---|---|---|---|---|---|
| Service time (s) | 131.4 | 131.9 | 147.7 | 153.6 | 141.1 | 143.1 |

* **Mean** 141.5 s.
* **Memory** stays flat at 2.17–2.32 GB.
* **CPU** about 88–90%.
* **Failures:** 0.
* Model load: 2.4 s when cached (once per worker start).

With one worker and N creators submitting at the same moment, creator k waits
for the k−1 checks before theirs:

| Creators at once | Wait for the last creator | Last creator's result after | Failures |
|---|---|---|---|
| 1 | 0 | **2.2 min** | 0 |
| 3 | 4.4 min | **6.9 min** | 0 |
| 5 | 9.4 min | **11.8 min** | 0 |
| 10 | ≈ 21 min* | **≈ 24 min*** | 0 (none of the measured jobs failed) |

\* Jobs 1–6 measured. Jobs 7–10 use the measured mean, because the test
machine's connection dropped during job 7.

**Trade-off:** the queue turns a crash into a wait. Memory no longer grows with
the number of creators; latency does.

## 3. Database: concurrency, isolation and the queue (1, 3, 5, 10 creators)

All creators acted **at the same moment**, each on their own connection as
`authenticated` under row-level security.

| Creators | Simultaneous writes | Cross-creator read/change/delete/write attempts | Violations | Queue: processed | Processed twice | Lost |
|---|---|---|---|---|---|---|
| 1 | 0.02 s, 0 errors | 1 | **0** | 1/1 | 0 | 0 |
| 3 | 0.04 s, 0 errors | 27 | **0** | 3/3 | 0 | 0 |
| 5 | 0.05 s, 0 errors | 85 | **0** | 5/5 | 0 | 0 |
| 10 | 0.11 s, 0 errors | 370 | **0** | 10/10 | 0 | 0 |

**What each creator tried:**
* counting all rows (they saw only their own: 1 campaign, 3 assets, 1 run);
* reading, updating and deleting another creator's run or asset;
* writing into another creator's campaign;
* calling the worker's claim function.

Every attempt was refused or saw nothing.

**Storage limit under a burst.** One creator fired six 400 MB uploads at the
same instant. 4 were accepted and 2 refused, ending at 1,780 MB, inside the
2 GB limit: the trigger's advisory lock serialises the race.

**Queue semantics (corrected).** `claim_next_verification_run` uses
`FOR UPDATE SKIP LOCKED`:
* no check is ever taken twice (verified);
* each worker takes a different one, so concurrency equals the number of
  workers. With 3 racing workers, 3 ran at once.

The "one check at a time" guarantee therefore comes from deploying **one**
worker, not from the database. That is also what makes horizontal scaling
possible later.

**App sessions.** Covered by the existing automated test
`test_app_supabase_session.py`: a second browser session gets its own Supabase
client and is not signed in.

## 4. Storage per creator

These figures are computed from measured file sizes.

| Item | Size | Where |
|---|---|---|
| Uploads (reel + 2 clips) | 57 MB | R2 (private, 7-day expiry) |
| Fixed reel | ~30 MB (measured 29.9–31.5 MB) | R2 |
| Frames (768×1365 JPEG, ~75 KB each, 5 fps) + OCR cache | ~10 MB | local disk of the host |
| Database rows | a few KB | Supabase |

* **One campaign is about 90 MB in R2.**
* The database enforces **2 GB per creator** and **5 GB in total**, so about
  50 live campaigns at once, kept 7 days.
* R2's free tier is 10 GB, so the 5 GB cap stays inside it.

## 5. Free hosting options checked (December 2026)

| Host | Resources | What fits | Caveat |
|---|---|---|---|
| Streamlit Community Cloud | ~2 cores, 690 MB–2.7 GB RAM | **1 check at a time** (peak 2.26 GB). A second simultaneous check exceeds the cap and restarts the app for everyone. | No separate worker process; the GitHub repo must be connected. |
| Hugging Face Spaces "CPU Basic" | 2 vCPU, 16 GB RAM (per docs) | in-session: ~6 concurrent by RAM, but each ~2× slower on 2 cores | 2026 community reports and staff replies: running Docker/Streamlit Spaces on CPU Basic now needs PRO, so not reliably free. |
| Your Mac + a tunnel (private beta only) | 4 cores here | as measured | Only up while the Mac is awake. |

## 6. The heavy-job guard (added after this assessment)

`product/guard.py` allows **one resource-intensive job at a time** across all
creator sessions on a host. It covers:
* checks;
* Smart Repair's render, read-back and final re-check;
* a worker process on the same host.

How it works:
* **Exclusivity:** an OS file lock, which works across threads and processes.
  The OS frees it if the process dies.
* **Release:** `try/finally` on completion, failure and cancellation. A creator
  who disconnects while waiting stops waiting.
* **No duplicates:** one job per creator at a time, and the button disappears
  while its job runs.

Re-measured with real models, every creator pressing "check" at the same
instant (3 s 4K excerpt + 1 raw clip each, so a run fits the test window):

| Creators at once | Without guard | With guard | Peak RAM | Failures | Waits (s) |
|---|---|---|---|---|---|
| 3 | out of memory in ~20 s | ✅ all 3 finished, one at a time (52–54 s each) | 2.72 GB | 0 | 0 / 52 / 105 |
| 5 | out of memory in ~20 s | ✅ 3 finished in the 170 s window, 2 still waiting normally | 2.68 GB | 0 | 0 / 54 / 109 / 164 |
| 10 | out of memory in ~40 s | ✅ 2 finished in the 150 s window, 8 still waiting normally | 2.45 GB | 0 | 0 / 58 / 118 |

**Automated tests** (`tests/test_guard.py` and `tests/test_app_streamlit.py`)
cover:
* 3, 5 and 10 simultaneous creators: never two at once, nobody lost;
* release after failure and after cancellation;
* a creator leaving while waiting;
* duplicate refusal and the timeout;
* a crashed worker process freeing the lock;
* the real app: a check waits for another creator's job, then completes correctly.

## 7. Is Streamlit Community Cloud reliable for CutGuard? **No.**

| Requirement | Community Cloud (free) | Measured need |
|---|---|---|
| RAM | 690 MB guaranteed, ~2.7 GB maximum, then the app is stopped | **2.26–2.72 GB for a single check** (models + video), plus Streamlit and uploads |
| Large uploads | Streamlit keeps an uploaded file in memory, and the app copies it once more | a 51 MB reel ≈ +100 MB; a 512 MB file ≈ +1 GB, which is over the cap on its own |
| CPU | ~2 cores, throttled | a check uses ~3.5 of 4 cores for ~2 min, so ~4–5 min there |
| FFmpeg rendering | possible (`packages.txt`) | 4K re-encode is CPU-bound, adding minutes |
| Models | downloaded on each cold start (~0.6 GB CLIP + EasyOCR) | the app sleeps when idle, so the first visitor waits |

Even with the guard, **one check alone reaches the memory cap**. The app
would be stopped mid-check and restart for everyone. It cannot be made
reliable there without reducing the models' memory, which would be a redesign.

**Free options that fit the measured needs:**
* **Oracle Cloud "Always Free":** an Arm VM with 4 cores and 24 GB. The same
  CPU architecture as the test machine, so it is measured to work. It needs an
  Oracle account; their sign-up asks for a card to verify identity, and
  Always Free resources are not charged.
* **The creator's own Mac + a free Cloudflare Tunnel:** public HTTPS link to
  the local app, with no new account for a temporary "quick tunnel". It is only
  online while the Mac is awake and the app is running. That suits a demo or a
  small invite-only beta.

## 8. Safe initial private-beta capacity

**Measured safe concurrency: 1 check at a time, 2 at most on a 4 GB machine.**

On the free Streamlit host (≈ 2.7 GB):
* **1 simultaneous check.**
* **≤ 10 invited creators**, if they don't all check at the same minute.
  A check takes about 2–4 minutes on 2 cores, so 10 creators doing a few checks
  a day rarely overlap.
* Overlap is likely during a live demo or a launch email. That is exactly when
  the in-session design fails.

With the guard in place (§6), simultaneous requests wait instead of crashing:
* **Hardware:** a host with ≥ 4 GB RAM.
* **Capacity:** ~10 invited creators with one check at a time. Expected wait
  ≈ 2.4 min × (number of people ahead in line).
* **Before inviting more:** turn on the queue (`CUTGUARD_ASYNC_JOBS=1`) with
  one worker, so the web process stays light. The guard keeps both from
  running heavy jobs at once.

## 9. Limits today (honest list)

* **CPU-bound.** One 18 s 4K reel plus 2 clips takes 2.2 min on 4 vCPU (about
  2× that on 2 vCPU). Cost grows with video length: frames are sampled at 5 fps
  and OCR runs on CPU.
* **Memory.** About 2.3 GB per running check; models are loaded per in-session check.
* **Smart Repair** (FFmpeg render + full re-check, 2–2.5 min in end-to-end
  runs) always runs in the creator's session, never in the queue.
* **One worker = one check at a time** for the whole beta.
* **Local caches** (frames, OCR, previews) live on the host's disk and are lost
  on restart. The data is safe in Supabase/R2; caches just rebuild.

## 10. Scaling strategy (for later, in order)

1. **Turn the queue on and keep one worker** (no code change). This turns
   crashes into waits, with flat memory.
2. **Move Smart Repair's render + re-check onto the same queue**, so all heavy
   work leaves the web process. The web tier then stays at about 300 MB per
   session.
3. **Add workers.** The database already hands each worker a different job
   (`SKIP LOCKED`) and recovers crashed workers via leases. Throughput scales
   linearly with workers: about 25 checks/hour each at 2.4 min.
4. **Cut the cost of each check:**
   * share one model per process (already true in the worker);
   * embed frames at lower resolution;
   * OCR only on frames CLIP flags;
   * cache embeddings per asset hash across checks;
   * a GPU worker for CLIP and OCR when volume justifies it (≈10× faster).
5. **Per-creator fairness.** At most 1 queued check per creator; show a queue
   position; autoscale workers on queue depth.
6. **Observability.** The worker already writes heartbeats and progress.
   Add a queue-depth / p95-latency view before raising the invite count.
