#!/bin/bash
# Keeps this Mac awake for as long as the sharing tunnel runs (macOS caffeinate). Stops by itself when the tunnel stops.
PID=$(pgrep -x cloudflared | head -1)
[ -n "$PID" ] || { echo "No sharing tunnel is running; nothing to keep awake."; exit 0; }
echo "Keeping this Mac awake while the sharing link runs (tunnel pid $PID). Close this window to allow sleep again."
exec caffeinate -dimsu -w "$PID"
