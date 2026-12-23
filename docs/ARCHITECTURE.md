# CutGuard AI – architecture (updated 16 Dec 2026)

**What it does.**
* **Input:** one finished reel, one brand-guide PDF, and optionally the creator's raw clips.
* **Verify:** checks the reel against every approved brand requirement.
* **Find:** for anything missing, finds the right moment in the raw clips.
* **Fix:** inserts it to produce a corrected, re-checked, downloadable reel.

```
Brand guide PDF ──► Requirements ──► creator approves checklist
                       (OpenAI structured output, or local parser)
Finished reel ──┐
Raw clips ──────┼─► Video analysis ──► Verification ──► Results ──► Smart Repair ──► fixed reel
                │   (frames 5 fps,       (measured /       (pass /      (insert, keep      (re-checked,
                │    metadata, OCR)       CLIP+OCR /        not sure /   soundtrack,        downloadable)
                │                         vision*)          missing +    warn first)
                │                                           candidates)
Supabase (auth, campaigns, runs, RLS) · Cloudflare R2 (private media, 7-day expiry) · *vision only with consent
```

## Components

| Layer | Module | Job |
|---|---|---|
| Requirements | `document_engine/pdf_extractor.py`, `llm_parser.py`, `requirement_parser.py`, `technical.py` | Page-cited text. OpenAI structured output with a Pydantic schema, or a local rule parser. Technical values (duration, aspect, formats) are parsed deterministically. |
| Video | `video_engine/frames.py`, `metadata.py`, `ocr.py`, `visual_embeddings.py`, `vision_reasoner.py` | Frames every 0.2 s (cached). Metadata from ffprobe, or from `ffmpeg -i` when ffprobe is absent. EasyOCR on CPU. CLIP ViT-B/32 (pinned revision, offline). Consent-gated OpenAI vision. |
| Verification | `verification_engine/engine.py` | Measured checks (duration, aspect, container) and OCR text checks. FAIL only for measured violations. |
| Retrieval | `verification_engine/retrieval.py` | The visual core (next section). |
| Agents | `agents/coordinator.py`, `video_analysis_agent.py`, `verification_agent.py` | Orchestration. Excludes the reel from its own library (SHA-256). Text recovery and refinement. Vision checks. |
| Repair | `repair/placement.py`, `assembler.py`, `audio.py` | Insertion points. One FFmpeg graph per render. Same-take merging. Sound and length notes before rendering. |
| Product | `product/store.py`, `supabase_store.py`, `persistence.py`, `restore.py`, `object_store.py`, `limits.py`, `worker.py` | Local SQLite or Supabase store. Interruption-safe media saving. Campaign restore. Queued worker with leases. |
| UI | `app.py` (Streamlit) | Upload → Checklist → Results → Fix & export. Plain language only: no IDs, scores or traces. |

## Visual verification and retrieval (`retrieval.py`)

1. **Concept vectors.** Each approved visual item is embedded from both the
   guide's wording and the parsed visual phrase, across four prompt templates.
   Text items use lettering templates.
2. **Competition.** A frame counts for an item only if that item is its best
   match and the score is above a floor of 0.28. Every other approved item is a
   rival; only near-identical duplicates (text similarity ≥ 0.97) are exempt.
   **Co-occurrence:** a frame may also count for an item that is unusual there
   (z ≥ 1.5 against all footage in the job) and clearly more unusual than every
   rival (by ≥ 1.0). An action filmed inside a required place then keeps its frames.
3. **Moments.** Runs of consecutive owned frames that never cross a shot cut
   (HSV-histogram cut detection).
   * A reel **pass** needs 3 frames for an action and 2 for an object.
   * Where it is shown is the run with the best single match. A near-tie with
     another moment is reported as "also possibly at …".
   * **Close calls** are re-decided on every frame of the moment, in both
     directions:
     * which verdicts: within 0.01 of the floor, or "possible match";
     * the rules: the same floor and rivals; ≥ 0.4 s for an object, ≥ 0.6 s for
       an action (`closer_look`, `video_engine/dense.py`).
   * Unconfirmed items record their *possible* reel moments (frames ≥ 0.26).
     These never make anything pass. Smart Repair never trims them, and the
     double-check can look at them.
4. **Recovery.**
   * Up to 3 candidate moments per item, ranked by evidence mass.
   * One shot cannot be handed to two unrelated items (`assign`).
   * Sibling items (text similarity ≥ 0.90, e.g. "prep – cutting" / "prep – cooking")
     may both claim a shot; it goes to the one it matches better.
   * Footage is whole shots between **frame-exact cuts** (`exact_cuts`).
   * The same footage is never offered twice.
5. **Text.**
   * OCR on about 1 frame per second; boxes are joined in reading order.
   * Decorative lettering counts as "partly readable" at ≥ 60% word coverage, which needs review.
   * When text isn't found, CLIP picks the 6 likeliest frames for a second OCR look.
   * Raw-clip text candidates are trimmed to where the words are readable.
6. **Consent-gated vision** (off by default; at most 3 stills per question).
   * Sees reel verdicts and recovery candidates, and is told which sibling item it must not confuse.
   * Also asked about possible moments of look-alikes, with the look-alike named.
   * In a fixed-reel re-check, it is asked exactly where Smart Repair placed each
     item's footage.
   * A "yes" confirms or moves a pass; all "no" withdraws a pass; "no" drops a candidate; "unsure" changes nothing.

## Smart Repair

* **What gets inserted.**
  * Only checked candidates (OCR-read or vision-confirmed) are pre-selected.
  * Possible matches need "Yes, this shows: …".
  * An item with nothing found has no clip.
* **Placement.** Suggested from the guide's order, never before the opening
  shot, snapped to the reel's own cuts. Every insert is adjustable.
* **Length** (`repair/fit.py`). Over the brand's maximum, the repair:
  * trims the tails of reel shots that show no brand item (each keeps ≥ 0.5 s;
    evidence shots are never touched);
  * then trims the added clips, down to 0.8 s;
  * otherwise asks the creator.
* **Rendering.** One FFmpeg filter graph:
  * one input per piece, each with a fast seek (a single `split` stream dropped frames);
  * trim, scale and crop to the reel's size, fps, concat;
  * the reel's audio plays straight through, with a fade and padding;
  * H.264 CRF 18, AAC, `+faststart`.
* **Warnings before rendering** (FFmpeg `silencedetect`):
  * music under the inserts;
  * timing shift;
  * silent tail;
  * an insert landing in silence;
  * the length rule (must be acknowledged).
* **After rendering.** The file is read back and every approved item is
  re-checked. "Ready to post" only when all of them pass.

**Verdict states for visual items**
* **Confirmed:** a vision "yes", or the creator's "Yes, it's there".
* **Likely:** CLIP-only. It needs one click, and it is not offered for repair.
* **Possible match / not detected:** as before.

## Data, privacy and security

* **Supabase (free plan):**
  * email/password auth, with sign-ups off;
  * Row-level security on every table;
  * runs saved with their approved checklist and file map, so a campaign reopens as left;
  * limits enforced by a database trigger: 512 MB per file, 2 GB per creator, 5 GB in total.
* **Cloudflare R2:** a private bucket with no public URLs and a 7-day lifecycle rule.
  The app also purges expired records when the creator returns.
* **Video processing** runs on the machine running CutGuard.
* **OpenAI receives only:**
  * brand-guide text (requirement extraction);
  * with the creator's consent, a few still frames (vision checks).
* **Creator-facing hardening:**
  * no tracebacks shown (`client.showErrorDetails = "none"`);
  * no developer toolbar;
  * the local launcher binds to 127.0.0.1.
