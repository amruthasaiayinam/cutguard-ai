#!/bin/bash
# Double-click in Finder: asks the vision model about the prepared stills in
# outputs/vision_eval (only those) and saves its answers next to them.
cd "$(dirname "$0")/.." || exit 1
if [ ! -f outputs/vision_eval/cases.json ]; then echo "Nothing prepared in outputs/vision_eval."; read -r -p "Press Return to close." _; exit 1; fi
.venv/bin/python evaluation/vision_eval.py ask 2>&1 | tee outputs/vision_eval/ask.log
echo; read -r -p "Finished. Press Return to close this window." _
