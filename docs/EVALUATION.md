# Evaluation on real footage (updated 16 Dec 2026, evening)

> Campaign names and the tagline are placeholders. The measurements come from real campaigns.

## Cross-campaign false passes (negative control + unseen reel)

**Setup**
* Every checklist (café, Patisserie A, Bakery B) runs on every reel: the 3 campaign
  reels plus an **unseen** café-family reel (`data/incorrect video.mov`,
  labelled before this work).
* That makes 12 combinations and 52 graded visual items (15 present, 37 absent).
* Product-level, via `evaluation/negative_eval.py [--vision]`.

| | Before | CLIP only (default) | With AI double-check |
|---|---|---|---|
| Absent item shown as "in your reel" | **11** | **0** (all 11 say "Likely, please confirm") | **1** |
| Present item confirmed / likely | shown 12 of 15 | 12 of 15 "likely" | **13 of 15 confirmed** |
| Time for all 12 checks | ~132 s | ~132 s | ~165 s (+25%) |
| OpenAI usage | none | none | 50 calls, 144 stills (≈4 calls per check; a few cents in total) |

**Notes on the numbers**
* The one remaining pass is the café guide's generic "café introduction"
  confirmed at 3.0 s on the Patisserie A reel, which does open with a café. The
  item's wording doesn't name the café, so the model is right about the words.
  **Guides should name the brand.**
* Present items missed:
  * café "cutting" on the unseen reel;
  * Bakery B's cream pastry, which the vision model calls inconsistently between calls.

**Negative descriptions were tested first and rejected.**
* **What was tried:** 1,061 standard ImageNet/COCO categories, with four
  generic CLIP-only rules:
  * raw scores;
  * z-score rank;
  * rank among related labels;
  * word ablation of the item's own wording.
* **Result:** none separated the false passes from real matches.
* **Why:** CLIP ViT-B/32 recognises the kind of thing (a dessert, a coffee scene)
  but not the details. Long checklist prompts also outscore short generic labels.
* **Reproduce:** `evaluation/negatives_experiment.py`, `evaluation/background_vocabulary.py`.

**Retrieval accuracy is unchanged:** 12 of 12 recoveries, 16 of 16 in the top 3,
and café 10/4/0 and 8/3/3.

**End to end, with a simulated creator** who confirms "likely" items only if
they are really there:
* Patisserie A: **7 of 7, "Ready to post"** without OpenAI.
* Bakery B: 4 of 7 without the double-check (look-alike pastries, and a pour the
  reel's resolution makes faint). With it: 7 of 7.

---

# Evaluation on real footage (updated 16 Dec 2026)

## 16 Dec 2026: three campaigns, before vs after

Two new real campaigns were added: **Patisserie A** and **Bakery B**. Each has a brand guide, a finished reel and raw clips. The method:
* **Truth first.** Hand-labelled from contact sheets and scene-cut times
  *before* any run (`data/*/truth_by_id.json`; footage is gitignored).
* **Checklists.** Read from each guide by the app's own reader.
* **Before vs after.** Before is the restore point `pre-improvements-20261216`.
  After has no campaign-specific code or tuning.

**Retrieval on all three campaigns, CLIP only** (`evaluation/multi_eval.py`, 22 graded items)

| | Before | After |
|---|---|---|
| Missing items recovered from the right clip | 11 of 12 (+4 correct "nothing to recover") | **12 of 12** (+4) |
| Right clip among the 3 offered | 15 of 16 | **16 of 16** |
| Items in the reel confirmed | 7 of 9 | 7 of 9 |
| False passes | 0 | 0 |

The café recovery stress test is unchanged:
* guide wording: 10 correct, 4 correct-none, 0 wrong;
* bare titles: 8 / 3 / 3.

**End to end in the real app** (`evaluation/campaign_eval.py`, `repair_e2e.py`)

| Campaign | Before | After (CLIP only) | After + AI double-check |
|---|---|---|---|
| Patisserie A | fixed reel 12.8 s, **over the 12 s limit**; 6/7 | 11.88 s; **7/7 "Ready to post"** | not run (no consent asked) |
| Bakery B | milk pour not found; nothing to fix | pour found at the exact truth; 7.87 s within 8 s; 4/7 | **7/7 "Ready to post"** |
| Café | 8/10 | 8/10, and the inserted footage is now really in the video | not run today |

**Negative control.** Each checklist was run on the other campaigns' reels:
* 6 false passes, identical before and after, so not caused by these changes.
* With *no* checklist item in the reel, only the 0.28 floor protects, and it
  gives way on rich 4K food footage.
* This is the most important open accuracy issue (see TECHNICAL_DECISIONS).

**Blue sofa (Patisserie A), investigated rather than lowering a threshold.**
* The score hovers at 0.276–0.289 against a 0.28 floor.
* Scored at every frame, the fixed reel shows the sofa matching for about
  0.5 s, as long as or longer than the original.
* The flip came from which 5-per-second frames were sampled.
* Close calls are now re-decided on every frame with the same rules.

**AI double-check on Bakery B** (gpt-4o-mini, a few stills, with permission):
* **Confirmed:** the recovered pour and the cream clip.
* **Rejected:** a weak yellow-pastry suggestion, correctly.
* **Reel verdicts:** confirmed the yellow pastry in the reel; in the fixed
  reel, it confirmed the inserted pour at its exact position.
* **Not deterministic:** the cream pastry was "unsure" in one call and "yes" in
  the next.

**Renderer bug found and fixed.**
* With several inserts, the old FFmpeg graph (one decoded stream `split` into
  many pieces) silently dropped inserted clips. In a synthetic test it lost 2
  of 3 inserts.
* Renders were therefore unreliable before this fix. The 11 Dec café render
  was checked by eye and looked right.

---

# Evaluation on real footage (11 Dec 2026)

All numbers are measured on the creator's real campaign. Nothing is synthetic.

**Footage**
* The finished café reel: 18.2 s, 2160×3840.
* Two raw libraries:
  * **Café Campaign:** `1210(1–3).mov`, 3 clips.
  * **Café shots:** `IMG_4101–4104.mov`, 4 clips.

**Ground truth.** Hand-labelled from 0.2–0.5 s contact sheets, in
`evaluation/cafe_ground_truth.json`: which file and seconds show each
requirement, plus where each item appears in the original and the fixed reel.

**Requirements**
* 7 content items: tagline lettering, strawberry cutting, strawberry cooking,
  iced matcha, coffee, finished strawberry waffle, café introduction.
* 3 technical items: 15–25 s, 9:16, MP4/MOV.

**Two checklist variants**
* **Parsed:** the checklist exactly as CutGuard's parser produced it, e.g.
  coffee → "Coffee machine dispensing coffee". This is what the app uses.
* **Titles:** bare titles only. Harder, and used as a stress test.

## Recovery: find the right raw moment

The stress test asks for every item in both libraries, including items
already in the reel: 14 cases.

| Variant | Before (old algorithm) | After (current, CLIP only) | Right answer among the 3 offered |
|---|---|---|---|
| Parsed | 9 correct, 4 correct-none, **1 wrong** | 10 correct, 4 correct-none, **0 wrong** | 14/14 |
| Titles | 9 correct, 1 correct-none, **4 wrong** | 8 correct, 3 correct-none, **3 wrong** | 13/14 |

The old app also never showed these searches for failed items. It pre-filled
`1210(1).mov 0–2 s` for every missing item, the "same wrong footage" bug.

## Consent-gated vision (gpt-4o-mini, run on the creator's Mac)

85 questions over 113 stills. Recovery covers the 12 visual cases.

| Variant | CLIP only | With vision |
|---|---|---|
| Parsed | 9 correct, 3 correct-none | 9 correct, 3 correct-none (every correct pick confirmed, every wrong alternative rejected) |
| Titles | 7 correct, 2 correct-none, 3 wrong | 8 correct, 2 correct-none, 1 wrong, 1 missed |

**Reel verdicts** (6 visual items × original and fixed reel):
* **Parsed:** CLIP gets 11 of 12 right; with vision, 12 of 12.
* **Remaining locations:**
  * Cooking's location in the fixed reel starts about 0.5 s early (at the cut from cutting).
  * With bare titles, the vision model rejected a correct "finished waffle" because the sauce was still being added.
* **Coffee location:**
  * Parsed checklist: the coffee machine at 8.2 s, by CLIP alone.
  * Bare titles: CLIP points at a chocolate-sauce pour; vision moves it to 8.2 s.

## Smart Repair, end to end in the real app (`evaluation/repair_e2e.py`)

* **Inputs:** café reel plus all 7 raw clips.
* **Inserted:** tagline lettering (OCR-read) and strawberry cutting and cooking
  (one continuous take, confirmed by the creator), at 0:06.
* **Output:** 20.47 s, H.264 2160×3840 at 30 fps with AAC; decodes with no errors.
* **Sound:** RMS per second identical to the original. The last 2.3 s are silent, as warned.
* **Checked by eye:** lettering, then cutting into cooking, matcha 8.4 s, coffee machine 10.6 s, waffle 17 s.
* **Re-check:** 9 of 10 pass. The decorative tagline is "partly readable", so
  the app asks the creator to confirm rather than claiming it.

## Automated tests

**16 Dec (evening):** 101 passed, 0 failed.

**16 Dec:**
* 99 passed, 0 failed.
* The 7 skipped are the PostgreSQL migration tests. They passed 7/7 on a
  disposable PostgreSQL 16.
* The 10-creator isolation run: 0 violations in 370 attempts, and no job lost
  or processed twice.

**11 Dec:** 74 passed and 7 skipped (the 7 are the PostgreSQL migration tests, which need a
disposable database; they passed 7/7 in a PostgreSQL 16 workspace). The
results are identical with ffprobe hidden from PATH, as on the creator's Mac.

## Reproduce

```
python evaluation/embed_cache.py                       # frames + CLIP embeddings
CUTGUARD_EVAL_VARIANT=parsed|titles python evaluation/recovery_eval.py current|new
python evaluation/product_eval.py cafe_campaign|cafe_shots
python evaluation/repair_e2e.py <guide.pdf> cafe_campaign,cafe_shots check|fix
python evaluation/vision_eval.py prepare|ask|grade      # ask needs OpenAI + consent
python evaluation/multi_eval.py cache && python evaluation/multi_eval.py   # all labelled campaigns
python evaluation/campaign_eval.py parse|check|fix data/<campaign> [--vision]
```
