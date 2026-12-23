#!/bin/bash
# Read-only: tests whether the current sharing link answers, from this Mac. Changes nothing.
cd "$(dirname "$0")/.." || exit 1
U=$(cat data/.share/url.txt); H=${U#https://}; OUT=data/.share/verify.txt
{ echo "== verify $(date '+%H:%M:%S')  $U"
  echo "-- DNS (this Mac): $(dscacheutil -q host -a name "$H" | grep -m1 ip_address || echo none)"
  IP=$(curl -s --max-time 15 -H 'accept: application/dns-json' "https://cloudflare-dns.com/dns-query?name=$H&type=A" | python3 -c 'import sys,json; d=json.load(sys.stdin); print(next((a["data"] for a in d.get("Answer",[]) if a.get("type")==1),""))' 2>/dev/null)
  echo "-- DNS (Cloudflare, over HTTPS): ${IP:-none}"
  echo "-- local app: $(curl -s -o /dev/null -w '%{http_code}' --max-time 10 http://127.0.0.1:8503/_stcore/health)"
  if [ -n "$IP" ]; then
    echo "-- link health: $(curl -s -o /dev/null -w '%{http_code}' --max-time 20 --resolve "$H:443:$IP" "$U/_stcore/health")"
    curl -s --max-time 20 --resolve "$H:443:$IP" "$U/" -o data/.share/link_index.html
    curl -s --max-time 10 http://127.0.0.1:8503/ -o data/.share/local_index.html
    cmp -s data/.share/link_index.html data/.share/local_index.html && echo "-- link page is identical to the private-beta app's page on 8503" || echo "-- link page differs from 8503 ($(wc -c < data/.share/link_index.html) bytes)"
    grep -o "<title>[^<]*</title>" data/.share/link_index.html | head -1
  fi
  OLD=$(cat data/.share/closed.txt 2>/dev/null | grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com')
  if [ -n "$OLD" ]; then OH=${OLD#https://}
    OIP=$(curl -s --max-time 15 -H 'accept: application/dns-json' "https://cloudflare-dns.com/dns-query?name=$OH&type=A" | python3 -c 'import sys,json; d=json.load(sys.stdin); print(next((a["data"] for a in d.get("Answer",[]) if a.get("type")==1),""))' 2>/dev/null)
    echo "-- old link $OLD: DNS ${OIP:-none}; health $( [ -n "$OIP" ] && curl -s -o /dev/null -w '%{http_code}' --max-time 15 --resolve "$OH:443:$OIP" "$OLD/_stcore/health" || echo 'n/a')"
  fi
  echo "-- tunnels running: $(pgrep -x cloudflared | wc -l | tr -d ' ')"
} > "$OUT" 2>&1; cat "$OUT"
