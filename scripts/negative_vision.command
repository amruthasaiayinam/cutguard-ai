#!/bin/bash
# Double-click in Finder: every checklist on every reel WITH the optional AI double-check
# (a few stills per item go to OpenAI; no whole videos).  Local test run: no Supabase, no R2.
# Results: data/negative_eval_vision.json and data/negative_eval_vision.log
# (to re-run only some checklists, list them in data/.neg_vision/only, e.g. "cafe")
cd "$(dirname "$0")/.." || exit 1
mkdir -p data/.neg_vision/out data/.neg_vision/store data/.neg_vision/locks
export CUTGUARD_PRIVATE_BETA=0 CUTGUARD_STORE_BACKEND=local CUTGUARD_OBJECT_STORE=local SUPABASE_URL= SUPABASE_ANON_KEY=
export CUTGUARD_OUTPUT_DIR="$PWD/data/.neg_vision/out" CUTGUARD_STORAGE_DIR="$PWD/data/.neg_vision/store" CUTGUARD_LOCK_DIR="$PWD/data/.neg_vision/locks"
ONLY=$(cat data/.neg_vision/only 2>/dev/null)   # optional: re-run only these checklists
.venv/bin/python evaluation/negative_eval.py --vision $ONLY 2>&1 | grep -v -i "warning" | tee data/negative_eval_vision.log
echo "DONE" >> data/negative_eval_vision.log
echo; read -r -p "Finished. Press Return to close this window." _
