#!/usr/bin/env bash
# CutGuard on an Oracle Cloud "Always Free" Ampere A1 VM (Ubuntu 22.04, arm64).
#
#   sudo bash install.sh cutguard-code.tar.gz .env
#
# Installs the app and the background worker as system services behind Caddy
# (automatic HTTPS at https://<public-ip-with-dashes>.sslip.io), downloads the
# CLIP/EasyOCR weights once, opens ports 80/443 in the VM firewall and deletes
# local media copies after 7 days (R2 already expires the originals).
# The worker needs the Supabase service_role key: asked once with hidden input
# and stored root/worker-only in /opt/cutguard/worker.env (never in the app's .env).
# Safe to run again to update.
set -euo pipefail
PKG=${1:?usage: sudo bash install.sh cutguard-code.tar.gz .env}
ENVFILE=${2:?usage: sudo bash install.sh cutguard-code.tar.gz .env}
APP=/opt/cutguard
[ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }

echo "== packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3-venv python3-pip ffmpeg libgl1 libglib2.0-0 curl gnupg debian-keyring debian-archive-keyring apt-transport-https
if ! apt-cache show caddy >/dev/null 2>&1; then   # Ubuntu 22.04 has no caddy package: use Caddy's official repository
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -y
fi
apt-get install -y caddy

echo "== firewall: allow web traffic (Oracle images reject everything but SSH by default)"
for port in 80 443; do
  iptables -C INPUT -p tcp --dport $port -m state --state NEW -j ACCEPT 2>/dev/null ||
    iptables -I INPUT 5 -p tcp --dport $port -m state --state NEW -j ACCEPT
done
command -v netfilter-persistent >/dev/null && netfilter-persistent save || true

echo "== app files"
id cutguard >/dev/null 2>&1 || useradd --system --home $APP --shell /usr/sbin/nologin cutguard
mkdir -p $APP/app $APP/data/storage $APP/data/cache $APP/data/outputs $APP/data/locks $APP/models
rm -rf $APP/app.new && mkdir $APP/app.new && tar -xzf "$PKG" -C $APP/app.new
rm -rf $APP/app.old && mv $APP/app $APP/app.old && mv $APP/app.new $APP/app
install -m 600 "$ENVFILE" $APP/app/.env
chown -R cutguard:cutguard $APP
if [ ! -s $APP/worker.env ]; then
  echo
  echo "The background worker needs your Supabase service_role key (Supabase > Project Settings > API keys)."
  read -r -s -p "Paste it here (the input stays hidden), then press Return: " SRK; echo
  [ -n "$SRK" ] || { echo "No key entered; run the installer again."; exit 1; }
  ( umask 077; printf 'SUPABASE_SERVICE_ROLE_KEY=%s\n' "$SRK" > $APP/worker.env ); unset SRK
fi
chown root:cutguard $APP/worker.env; chmod 640 $APP/worker.env

echo "== Python environment (CPU-only PyTorch)"
[ -x $APP/venv/bin/python ] || python3 -m venv $APP/venv
$APP/venv/bin/pip install -q --upgrade pip
$APP/venv/bin/pip install -q torch==2.8.0 torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cpu
$APP/venv/bin/pip install -q -r $APP/app/requirements.txt

echo "== model weights (downloaded once, loaded offline afterwards)"
cd $APP/app
sudo -u cutguard env CUTGUARD_MODEL_CACHE=$APP/models HF_HUB_OFFLINE=0 $APP/venv/bin/python scripts/fetch_models.py
sudo -u cutguard env CUTGUARD_MODEL_CACHE=$APP/models $APP/venv/bin/python scripts/check_models.py

echo "== service"
cat > /etc/systemd/system/cutguard.service <<UNIT
[Unit]
Description=CutGuard AI (Streamlit)
After=network-online.target
Wants=network-online.target

[Service]
User=cutguard
WorkingDirectory=$APP/app
Environment=CUTGUARD_MODEL_CACHE=$APP/models
Environment=CUTGUARD_STORAGE_DIR=$APP/data/storage
Environment=CUTGUARD_CACHE_DIR=$APP/data/cache
Environment=CUTGUARD_OUTPUT_DIR=$APP/data/outputs
Environment=CUTGUARD_LOCK_DIR=$APP/data/locks
Environment=HF_HUB_OFFLINE=1
Environment=CUTGUARD_ASYNC_JOBS=1
ExecStart=$APP/venv/bin/python -m streamlit run app.py --server.address 127.0.0.1 --server.port 8501 --server.headless true --server.fileWatcherType none
Restart=always
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=true

[Install]
WantedBy=multi-user.target
UNIT

echo "== background worker (one job at a time; shares the heavy-job lock with the app)"
cat > /etc/systemd/system/cutguard-worker.service <<UNIT
[Unit]
Description=CutGuard AI background verification worker
After=network-online.target
Wants=network-online.target

[Service]
User=cutguard
WorkingDirectory=$APP/app
EnvironmentFile=$APP/worker.env
Environment=CUTGUARD_MODEL_CACHE=$APP/models
Environment=CUTGUARD_STORAGE_DIR=$APP/data/storage
Environment=CUTGUARD_CACHE_DIR=$APP/data/cache
Environment=CUTGUARD_OUTPUT_DIR=$APP/data/outputs
Environment=CUTGUARD_LOCK_DIR=$APP/data/locks
Environment=HF_HUB_OFFLINE=1
ExecStart=$APP/venv/bin/python worker.py
Restart=always
RestartSec=10
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=true

[Install]
WantedBy=multi-user.target
UNIT

echo "== daily cleanup of local media copies older than 7 days"
cat > /etc/systemd/system/cutguard-cleanup.service <<UNIT
[Unit]
Description=Delete CutGuard local media copies older than 7 days
[Service]
Type=oneshot
ExecStart=/usr/bin/find $APP/data/storage $APP/data/cache $APP/data/outputs -type f -mtime +7 -delete
UNIT
cat > /etc/systemd/system/cutguard-cleanup.timer <<UNIT
[Unit]
Description=Daily CutGuard media cleanup
[Timer]
OnCalendar=daily
Persistent=true
[Install]
WantedBy=timers.target
UNIT

echo "== HTTPS (Caddy + Let's Encrypt on an sslip.io name for this IP)"
IP=$(curl -s -4 https://ifconfig.me || curl -s -4 https://api.ipify.org)
HOST="$(echo "$IP" | tr . -).sslip.io"
cat > /etc/caddy/Caddyfile <<CADDY
$HOST {
    encode gzip
    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        X-Content-Type-Options "nosniff"
        X-Frame-Options "DENY"
        Referrer-Policy "strict-origin-when-cross-origin"
        Permissions-Policy "camera=(), microphone=(), geolocation=()"
        -Server
    }
    reverse_proxy 127.0.0.1:8501
}
CADDY

systemctl daemon-reload
systemctl enable --now cutguard.service cutguard-worker.service cutguard-cleanup.timer
systemctl restart cutguard.service cutguard-worker.service
systemctl enable caddy && systemctl restart caddy
sleep 8
systemctl is-active cutguard.service cutguard-worker.service caddy
echo
echo "CutGuard is live at: https://$HOST"
