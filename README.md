# CutGuard AI — Every edit. Verified.

**The brief said ten things. Did the final cut deliver all ten?**

CutGuard AI is quality control for video. Give it the brief and the finished cut. It spots what's missing, finds it in your raw footage and edits it back in.

**Made for** agencies, brand teams, studios, editors and content creators: anyone who has to deliver video that matches a brief.

## Why I built it

Every brief asks for specific shots, wording, length and format. With several people and versions involved, it is easy to miss one and only hear about it from the client. CutGuard catches it first.

## How it works

1. **Upload** the brief or brand guide (PDF), the finished video and, optionally, the raw clips.
2. **Checklist:** CutGuard turns the brief into a checklist, and you approve it.
3. **Results:** each item shows its evidence, with the frame and time. When the AI isn't sure, it asks you instead of guessing.
4. **Fix and export:** approved clips are inserted, the soundtrack is kept, and the new cut is checked again.

## Under the hood

```mermaid
flowchart TD
    A["Brief or brand guide (PDF)"] --> B["Checklist<br/>you approve it"]
    C["Finished video"] --> D["Video analysis<br/>frames, text, metadata"]
    E["Raw clips (optional)"] --> D
    B --> F{"Does the video match<br/>each item?"}
    D --> F
    F -->|Yes| G["Passed, with evidence"]
    F -->|Not sure| H["Asks you"]
    F -->|Missing| I["Searches the raw clips"]
    I --> J["Smart Repair<br/>inserts the clips you approve"]
    J --> K["New cut, checked again"]
```

Details are in the [architecture notes](docs/ARCHITECTURE.md).

## Results on real footage

Tested so far on short vertical videos from three real food and café campaigns:

- With CLIP alone, 12 of 12 missing items were recovered from the right raw clip.
- Two of the three repaired reels passed their whole checklist, one of them with the optional AI double-check. The third passed 8 of 10 items.

Method, limits and failures are in the [evaluation](docs/EVALUATION.md).

**Built with:** Python, Streamlit, CLIP, EasyOCR, FFmpeg, OpenAI (optional), Supabase and Cloudflare R2.

## Run

1. Install Python 3.11 (recommended), FFmpeg and FFprobe. On macOS: `brew install ffmpeg`.
2. Create an isolated environment and install: `python -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt`.
3. Start: double-click `scripts/run_local.command` (listens on this Mac only), or `streamlit run app.py --server.address 127.0.0.1`.
4. Upload the brand guide PDF and **one finished reel**. Raw clips are optional: add them to let Recovery Studio search for footage that is missing or unclear in the reel. Extract requirements, edit/approve them, then run verification.
5. Tests: `pytest`. Real-video tests generate clips with FFmpeg. CLIP/OCR tests run when the model weights are cached locally; database tests run when `CUTGUARD_TEST_DATABASE_URL` points at a disposable PostgreSQL.
6. Developer check from the terminal: `python scripts/check_campaign.py --guide guide.pdf --reel final.mov --raw clip1.mov clip2.mov`.

## What is implemented

- **Checklist:** requirements extracted from the brand guide with page citations (OpenAI structured output, or a local parser). The creator approves them.
- **Measured checks:** duration, aspect ratio and real container from ffprobe, or from `ffmpeg -i` when ffprobe is absent.
- **Visual checks on the finished reel:** CLIP with competing requirements, consecutive-frame evidence inside one shot, and an optional consent-gated vision check.
- **Text checks:** OCR, including a second look at short or decorative lettering.
- **Recovery:** finds missing moments in the raw clips. Text candidates are OCR-checked; possible matches need the creator's confirmation.
- **Smart Repair:** inserts checked or approved footage, keeps the soundtrack, warns about sound and length first, re-checks the result and offers a playable download.
- **Campaign restore:** files, checklist, results and fixed reel come back when a campaign is reopened. Background checks are picked up when they finish.

See [architecture](docs/ARCHITECTURE.md), [evaluation on real footage](docs/EVALUATION.md),
[decisions and limitations](docs/TECHNICAL_DECISIONS.md) and the [demo walkthrough](docs/DEMO_WALKTHROUGH.md).

## Private-beta operations

CutGuard supports invite-only Supabase authentication, isolated campaigns,
private Cloudflare R2 media paths, a seven-day R2 lifecycle rule, and 512 MB
per-file / 2 GB per-creator / 5 GB shared beta limits. The app preserves the
current local verification workflow while recording progress and results for
signed-in creators. A separate, one-at-a-time worker is included for deployed
CPU processing; see [deployment notes](docs/DEPLOYMENT.md). No cloud host is
provisioned by this repository.

## Privacy and architecture

Video processing stays in the local/deployed CPU worker. The optional vision
step sends selected candidate still frames to OpenAI only after the creator
checks the explicit consent control. `storage/`, `cache/`, and `outputs/` are
gitignored. `document_engine` converts source data to validated requirements;
`video_engine` gathers metadata, frames, and OCR; `verification_engine` routes
rules; `reporting` saves traceable results; `recovery` creates source clips
without modifying the edit.
