from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")
DATA = ROOT / "data"
# Overridable so a deployment can mount a volume and tests can use temp dirs.
STORAGE = Path(os.getenv("CUTGUARD_STORAGE_DIR", str(ROOT / "storage")))
CACHE = Path(os.getenv("CUTGUARD_CACHE_DIR", str(ROOT / "cache")))
OUTPUTS = Path(os.getenv("CUTGUARD_OUTPUT_DIR", str(ROOT / "outputs")))
for directory in (STORAGE, CACHE, OUTPUTS):
    directory.mkdir(parents=True, exist_ok=True)

# Model caches.  Deployment images bake the weights into CUTGUARD_MODEL_CACHE at
# build time (see Dockerfile) so that a worker never depends on a runtime
# download; local development keeps the existing cache/ folders.
MODEL_CACHE = Path(os.getenv("CUTGUARD_MODEL_CACHE", str(CACHE)))
HF_CACHE = MODEL_CACHE / "huggingface"
EASYOCR_CACHE = MODEL_CACHE / "easyocr"
HF_CACHE.mkdir(parents=True, exist_ok=True)
EASYOCR_CACHE.mkdir(parents=True, exist_ok=True)
# Must be set before huggingface_hub is first imported anywhere: it reads these
# once.  Offline by default so a job never waits on (or silently depends on) the
# network; scripts/fetch_models.py turns it off explicitly at build time.
os.environ.setdefault("HF_HOME", str(HF_CACHE))
os.environ.setdefault("HF_HUB_OFFLINE", "1")
CLIP_MODEL_ID = os.getenv("CUTGUARD_CLIP_MODEL", "openai/clip-vit-base-patch32")
CLIP_MODEL_REVISION = os.getenv("CUTGUARD_CLIP_REVISION") or None

# Optional local demo.  These are only file locations; no verification logic or
# expected outcome depends on them.  The finished reel is deliberately NOT part
# of the raw-clip library.
DEMO_CAMPAIGN = {
    "guide": DATA / "Creator_Guide.pdf",
    "reel": DATA / "original video.mov",
    "raw_clips": [DATA / "incorrect video.mov"],
}

# Raw CLIP cosine similarities are ranking scores, not probabilities.  These
# defaults are conservative starting points and must be tuned on labelled
# creator footage before anyone treats them as calibrated.
VISUAL_THRESHOLD = float(os.getenv("CUTGUARD_VISUAL_THRESHOLD", "0.27"))
VISUAL_MIN_SUPPORT_FRAMES = int(os.getenv("CUTGUARD_VISUAL_MIN_SUPPORT_FRAMES", "2"))
ACTIVITY_MIN_SUPPORT_FRAMES = int(os.getenv("CUTGUARD_ACTIVITY_MIN_SUPPORT_FRAMES", "3"))
SEGMENT_GAP_SECONDS = float(os.getenv("CUTGUARD_SEGMENT_GAP_SECONDS", "1.0"))
# Two requirement prompts at least this similar (CLIP text cosine) describe the
# same thing and must not act as each other's rival.  Measured on the Cafe A
# guide: paraphrases ~0.91; distinct concepts (cut vs cook, lettering vs café)
# 0.70-0.84.  Uncalibrated beyond that one guide.
RIVAL_DUPLICATE_SIMILARITY = float(os.getenv("CUTGUARD_RIVAL_DUPLICATE_SIMILARITY", "0.88"))
TEXT_FUZZY_THRESHOLD = int(os.getenv("CUTGUARD_TEXT_FUZZY_THRESHOLD", "85"))
# Footage retrieval (verification_engine/retrieval.py).  Uncalibrated defaults.
RETRIEVAL_FLOOR = float(os.getenv("CUTGUARD_RETRIEVAL_FLOOR", "0.28"))
RETRIEVAL_TIE = float(os.getenv("CUTGUARD_RETRIEVAL_TIE", "0.0"))
RETRIEVAL_DUPLICATE = float(os.getenv("CUTGUARD_RETRIEVAL_DUPLICATE", "0.97"))
RETRIEVAL_LOW_FLOOR = float(os.getenv("CUTGUARD_RETRIEVAL_LOW_FLOOR", "0.26"))
# Recovered footage: long enough to recognise the action, short enough to keep the reel tight.
RECOVERY_MIN_SECONDS = float(os.getenv("CUTGUARD_RECOVERY_MIN_SECONDS", "0.8"))
RECOVERY_MAX_SECONDS = float(os.getenv("CUTGUARD_RECOVERY_MAX_SECONDS", "3.0"))
RETRIEVAL_SHOT_JOIN = float(os.getenv("CUTGUARD_RETRIEVAL_SHOT_JOIN", "0.03"))
RETRIEVAL_ANCHOR = float(os.getenv("CUTGUARD_RETRIEVAL_ANCHOR", "0.29"))
RETRIEVAL_SIBLING = float(os.getenv("CUTGUARD_RETRIEVAL_SIBLING", "0.90"))
# Co-occurring items (an action filmed inside a required place): a frame may also count for an
# item that is unusual there (z-score against all footage in the job >= STANDOUT_Z) and clearly
# more unusual than every competing item (by STANDOUT_GAP), even if a "background" item has a
# higher raw score.  Set STANDOUT_Z to a large value to disable.
RETRIEVAL_STANDOUT_Z = float(os.getenv("CUTGUARD_RETRIEVAL_STANDOUT_Z", "1.5"))
RETRIEVAL_STANDOUT_GAP = float(os.getenv("CUTGUARD_RETRIEVAL_STANDOUT_GAP", "1.0"))
# Two separate reel moments whose best match differs by less than this are both reported.
RETRIEVAL_CLOSE_CALL = float(os.getenv("CUTGUARD_RETRIEVAL_CLOSE_CALL", "0.004"))
# A reel verdict this close to the floor (or "possible match") is decided on every frame of the
# moment instead of 5 samples a second: same floor, same competing items, same minimum duration.
RETRIEVAL_CLOSE_BAND = float(os.getenv("CUTGUARD_RETRIEVAL_CLOSE_BAND", "0.01"))
SAMPLE_STEP_SECONDS = 0.2   # VideoAnalysisAgent samples 5 frames a second
ASPECT_TOLERANCE = float(os.getenv("CUTGUARD_ASPECT_TOLERANCE", "0.02"))
MAX_UPLOAD_MB = int(os.getenv("CUTGUARD_MAX_UPLOAD_MB", "512"))
# Kept as a module-level compatibility flag because the Streamlit entry point
# imports it during every script rerun.
OPENAI_ENABLED = bool(os.getenv("OPENAI_API_KEY"))
