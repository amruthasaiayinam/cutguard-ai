#!/bin/bash
# Double-click in Finder: runs the Bakery B test campaign WITH the optional AI double-check
# (a few still images from the Bakery B footage go to OpenAI; nothing else, no whole videos).
# Local test run only: no Supabase, no R2; results go to data/bakery-collab/eval/vision/.
cd "$(dirname "$0")/.." || exit 1
c=data/bakery-collab
mkdir -p "$c/eval/vision/out" "$c/eval/vision/store" "$c/eval/vision/locks"
export CUTGUARD_PRIVATE_BETA=0 CUTGUARD_STORE_BACKEND=local CUTGUARD_OBJECT_STORE=local SUPABASE_URL= SUPABASE_ANON_KEY=
export CUTGUARD_OUTPUT_DIR="$PWD/$c/eval/vision/out" CUTGUARD_STORAGE_DIR="$PWD/$c/eval/vision/store" CUTGUARD_LOCK_DIR="$PWD/$c/eval/vision/locks"
{ echo "== check (AI double-check on)"; .venv/bin/python evaluation/campaign_eval.py check "$c" --vision
  echo "== fix (AI double-check on)";   .venv/bin/python evaluation/campaign_eval.py fix "$c" --vision; } 2>&1 | grep -v -i "warning" | tee "$c/eval/vision/run.log"
echo "DONE" >> "$c/eval/vision/run.log"
echo; read -r -p "Finished. Press Return to close this window." _
