#!/bin/bash
# Double-click in Finder: reads the brand guide of each test campaign in data/ the way
# the app does (guide text only goes to OpenAI; no footage) and saves the checklist
# to data/<campaign>/eval/requirements.json.
cd "$(dirname "$0")/.." || exit 1
for c in data/patisserie-collab data/bakery-collab; do
  echo "== $c"; .venv/bin/python evaluation/campaign_eval.py parse "$c" 2>&1 | grep -v Warning
done | tee data/parse.log
echo; read -r -p "Finished. Press Return to close this window." _
