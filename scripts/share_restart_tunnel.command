#!/bin/bash
# Closes ONLY the old tunnel (the private-beta app on 8503 keeps running), then starts a new tunnel to it.
cd "$(dirname "$0")/.." || exit 1
echo "== closing the old tunnel only"
pkill -9 -f "share_private_beta.command" 2>/dev/null   # old wrapper, killed hard so its cleanup cannot stop the app
pkill -x cloudflared 2>/dev/null; sleep 2
pgrep -x cloudflared >/dev/null && { echo "The old tunnel is still running; stopping here."; read -r -p "Press Return." _; exit 1; }
echo "old tunnel closed: $(cat data/.share/url.txt 2>/dev/null)" | tee data/.share/closed.txt
exec bash scripts/share_private_beta.command tunnel
