#!/bin/bash
# TEMPORARY invite-only sharing of CutGuard from this Mac (fallback while Oracle has no free capacity).
#
# What is shared: ONLY the real private-beta app (Supabase sign-in, invite-only accounts, private R2 storage,
# creator AI consent off by default). The no-sign-in local test mode (port 8502) is never shared.
# Nothing is shared until you type START. Press Ctrl+C (or close this window) to stop sharing at once.
#
#   share_private_beta.command          checks, then asks before sharing
#   share_private_beta.command check    checks only (writes data/.share/check.txt; shares nothing)
cd "$(dirname "$0")/.." || exit 1
PORT=8503
mkdir -p data/.share && chmod 700 data/.share
CHECK=data/.share/check.txt

# Force the private-beta configuration (these override anything in .env).
export CUTGUARD_PRIVATE_BETA=1 CUTGUARD_STORE_BACKEND=supabase CUTGUARD_OBJECT_STORE=r2 CUTGUARD_ASYNC_JOBS=0
export CUTGUARD_STORAGE_DIR="$PWD/data/.share/storage" CUTGUARD_OUTPUT_DIR="$PWD/data/.share/outputs"
export CUTGUARD_CACHE_DIR="$PWD/data/.share/cache" CUTGUARD_LOCK_DIR="$PWD/data/.share/locks"

echo "== CutGuard private-beta sharing check  ($(date '+%Y-%m-%d %H:%M'))" | tee "$CHECK"
echo "code: $(git branch --show-current) $(git log --oneline -1 | cut -c1-60)" | tee -a "$CHECK"
fail=0
ok(){ echo "PASS  $1" | tee -a "$CHECK"; }
bad(){ echo "FAIL  $1" | tee -a "$CHECK"; fail=1; }

[ -x .venv/bin/python ] && ok "project Python (.venv)" || bad "no .venv/bin/python"

# Names and the Supabase sign-up setting only: no secret value is printed or written.
.venv/bin/python - >>"$CHECK" 2>&1 <<'PY'
import requests
from dotenv import dotenv_values
env = dotenv_values(".env")
need = ["SUPABASE_URL", "SUPABASE_ANON_KEY", "R2_ENDPOINT", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"]
missing = [k for k in need if not env.get(k)]
print(("FAIL  .env missing: " + ", ".join(missing)) if missing else "PASS  .env has Supabase and R2 settings (values not shown)")
try:
    r = requests.get(env["SUPABASE_URL"].rstrip("/") + "/auth/v1/settings",
                     headers={"apikey": env["SUPABASE_ANON_KEY"]}, timeout=15)
    r.raise_for_status(); settings = r.json()
    if settings.get("disable_signup") is True:
        print("PASS  Supabase public sign-up is disabled (invite-only)")
    else:
        print("FAIL  Supabase public sign-up is NOT disabled: will not share")
except Exception as exc:
    print("FAIL  could not read Supabase auth settings:", type(exc).__name__, str(exc)[:120].replace(env.get("SUPABASE_ANON_KEY") or "#", "***"))
try:
    import supabase, boto3, streamlit  # noqa: F401
    print("PASS  supabase, boto3 and streamlit are installed")
except Exception as exc:
    print("FAIL  missing package:", exc)
PY
grep -q "^FAIL" "$CHECK" && fail=1

CF=$(command -v cloudflared || ls "$PWD/data/.share/bin/cloudflared" /opt/homebrew/bin/cloudflared /usr/local/bin/cloudflared 2>/dev/null | head -1)
if [ -z "$CF" ] && [ "${1:-}" != check ] && command -v brew >/dev/null; then
  echo "cloudflared (Cloudflare's free tunnel tool, no account needed) is not installed."
  read -r -p "Type INSTALL to install it with Homebrew now (anything else skips): " a
  [ "$a" = INSTALL ] && brew install cloudflared && CF=$(command -v cloudflared)
fi
if [ -n "$CF" ]; then ok "cloudflared found ($CF)"; else
  bad "cloudflared not installed (free, no account). Homebrew: $(command -v brew >/dev/null && echo present || echo missing)"; fi
if [ "${1:-}" = tunnel ]; then
  # Tunnel-only: the app already running on $PORT must be the private-beta app, on this Mac only.
  APID=$(lsof -nP -t -iTCP:$PORT -sTCP:LISTEN 2>/dev/null | head -1)
  if [ -z "$APID" ]; then bad "no app is running on port $PORT"
  else
    lsof -nP -a -p "$APID" -iTCP:$PORT -sTCP:LISTEN 2>/dev/null | grep -q "127.0.0.1:$PORT" && ok "app on $PORT listens on this Mac only" || bad "app on $PORT listens beyond this Mac"
    ENVS=$(ps eww -p "$APID" -o command= 2>/dev/null)
    echo "$ENVS" | grep -q "CUTGUARD_PRIVATE_BETA=1" && echo "$ENVS" | grep -q "CUTGUARD_STORE_BACKEND=supabase" && echo "$ENVS" | grep -q "streamlit run app.py" \
      && ok "app on $PORT is the private-beta app (sign-in on, Supabase store)" || bad "app on $PORT is not confirmed as the private-beta app"
    curl -fs http://127.0.0.1:$PORT/_stcore/health >/dev/null && ok "app on $PORT answers" || bad "app on $PORT does not answer"
  fi
else
  lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1 && bad "port $PORT is already in use" || ok "port $PORT is free"
fi
pgrep -x cloudflared >/dev/null && bad "a cloudflared tunnel is already running: nothing else may be shared" || ok "no tunnel is running (nothing, including the no-sign-in test app on 8502, is exposed)"
if lsof -nP -iTCP:8502 -sTCP:LISTEN 2>/dev/null | grep -q LISTEN; then
  lsof -nP -iTCP:8502 -sTCP:LISTEN 2>/dev/null | grep -q "127.0.0.1:8502" && ok "test app on 8502 listens on this Mac only (127.0.0.1) and is not tunnelled" || bad "something on 8502 listens beyond this Mac"
else ok "no test app on 8502"; fi
[ -e data/.share/url.txt ] && echo "INFO  an earlier link existed: $(cat data/.share/url.txt) (quick-tunnel links are never reused)" | tee -a "$CHECK"

if [ "$fail" != 0 ]; then echo "RESULT: NOT READY (see FAIL lines). Nothing was shared." | tee -a "$CHECK"
  [ "${1:-}" = check ] || read -r -p "Press Return to close." _; exit 1; fi
echo "RESULT: READY. Nothing has been shared yet." | tee -a "$CHECK"
[ "${1:-}" = check ] && exit 0

echo
echo "Sharing makes a temporary public web address that shows ONLY the CutGuard sign-in page."
echo "Only people with a CutGuard (Supabase) account you invited can get past it."
if [ "${1:-}" = start ] || [ "${1:-}" = tunnel ]; then echo "Started by the owner's request (${1})."; else
read -r -p "Type START and press Return to begin sharing (anything else quits): " answer
[ "$answer" = START ] || { echo "Not started."; exit 0; }; fi

cleanup(){ echo; echo "Stopping sharing..."; kill $TUN $APP 2>/dev/null; wait 2>/dev/null; echo "Stopped. The address no longer works."; }
trap cleanup EXIT INT TERM
APP=""
if [ "${1:-}" != tunnel ]; then
.venv/bin/python -m streamlit run app.py --server.port $PORT --server.address 127.0.0.1 --server.headless true \
  --server.enableStaticServing false >data/.share/app.log 2>&1 & APP=$!
fi
for i in $(seq 60); do curl -fs http://127.0.0.1:$PORT/_stcore/health >/dev/null && break; sleep 1; done
"$CF" tunnel --no-autoupdate --protocol http2 --url http://127.0.0.1:$PORT >data/.share/tunnel.log 2>&1 & TUN=$!
URL=""; for i in $(seq 60); do URL=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' data/.share/tunnel.log | head -1); [ -n "$URL" ] && break; sleep 1; done
[ -n "$URL" ] || { echo "The tunnel did not start; see data/.share/tunnel.log"; exit 1; }
[ -e data/.share/url.txt ] && cp data/.share/url.txt "data/.share/url-$(date +%Y%m%d-%H%M%S).old"
echo "$URL" > data/.share/url.txt
curl -fs "$URL/_stcore/health" >/dev/null 2>&1 && echo "Link answers." || echo "(The link can take up to a minute to answer.)"
echo
echo "SHARING:  $URL"
echo "Send this only to invited creators. Keep this window open; Ctrl+C stops sharing."
wait $TUN
