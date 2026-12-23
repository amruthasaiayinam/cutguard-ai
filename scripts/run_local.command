#!/bin/bash
# Double-click in Finder (or run in Terminal) to start CutGuard AI locally.
# Uses the project's own .venv and .env; nothing is installed or changed.
cd "$(dirname "$0")/.." || exit 1
echo "CutGuard AI - branch: $(git branch --show-current 2>/dev/null) - $(git log --oneline -1 2>/dev/null)"
if [ ! -x .venv/bin/python ]; then
  echo "No .venv found. Create it first: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"
  read -r -p "Press Return to close." _; exit 1
fi
echo "Opening http://localhost:8501 - press Ctrl+C in this window to stop."
# Listens on this Mac only (127.0.0.1), never on the local network.
exec .venv/bin/python -m streamlit run app.py --server.port 8501 --server.address 127.0.0.1
