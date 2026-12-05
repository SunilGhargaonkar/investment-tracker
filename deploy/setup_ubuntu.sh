#!/usr/bin/env bash
# First-time install on Ubuntu (tested on Oracle Cloud Ubuntu images). Run from a clone of the repo:
#     sudo bash deploy/setup_ubuntu.sh
# Safe to run again: it keeps existing config, keys and data.
set -euo pipefail

if [[ $EUID -ne 0 ]]; then echo "Run with sudo."; exit 1; fi

REPO="$(cd "$(dirname "$0")/.." && pwd)"
APP=/opt/t212-tracker
DATA=/var/lib/t212-tracker
CONF=/etc/t212-tracker
BACKUPS=/var/backups/t212-tracker

echo "==> packages"
apt-get update -y
apt-get install -y python3 python3-venv python3-pip

echo "==> service user"
id t212 >/dev/null 2>&1 || useradd --system --home-dir "$APP" --shell /usr/sbin/nologin t212

echo "==> code"
mkdir -p "$APP"
# copy the code, never the local database, keys or virtualenv
(cd "$REPO" && tar --exclude=.git --exclude=.venv --exclude='*.db' --exclude='.env' \
    --exclude=public-release --exclude=.idea --exclude=.claude --exclude=__pycache__ -cf - .) | tar -xf - -C "$APP"
python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install --upgrade pip >/dev/null
"$APP/.venv/bin/pip" install -r "$APP/requirements.txt"

echo "==> data and config"
mkdir -p "$DATA" "$CONF" "$BACKUPS"
chown t212:t212 "$DATA" "$BACKUPS"
chmod 750 "$DATA" "$BACKUPS"
if [[ ! -f "$CONF/app.env" ]]; then
  SECRET=$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')
  cat > "$CONF/app.env" <<EOF
# Read by both services. Keep this file readable by root and the t212 user only.
DB_PATH=$DATA/tracker.db
MASTER_KEY_FILE=$CONF/master.key
SECRET_KEY=$SECRET
COOKIE_SECURE=0
TZ=Europe/London
NTFY_SERVER=https://ntfy.sh
POLL_SECONDS=60
DROP_ALERT_PCT=10
MAX_WEIGHT_PCT=25
CURRENCY_SYMBOL=£
GBP_PER_USD=0.74
EOF
  echo "    wrote $CONF/app.env"
fi
chown root:t212 "$CONF/app.env"
chmod 640 "$CONF/app.env"

if [[ ! -f "$CONF/master.key" ]]; then
  # the master key encrypts every stored Trading 212 key; created once, never regenerated
  # created as root: /etc/t212-tracker belongs to root, and ownership is handed to t212 below
  cd "$APP" && env MASTER_KEY_FILE="$CONF/master.key" "$APP/.venv/bin/python" -m t212tracker.presentation.cli gen-key --write
fi
chown t212:t212 "$CONF/master.key"
chmod 400 "$CONF/master.key"

echo "==> database"
sudo -u t212 bash -c "set -a; . $CONF/app.env; set +a; cd $APP && $APP/.venv/bin/python -m t212tracker.presentation.cli init-db"

echo "==> owner command: t212-manage"
cat > /usr/local/bin/t212-manage <<'EOF'
#!/usr/bin/env bash
# Runs the owner commands as the service user with the app's settings, e.g.  t212-manage create-user alice
exec sudo -u t212 bash -c 'set -a; . /etc/t212-tracker/app.env; set +a; cd /opt/t212-tracker && exec .venv/bin/python -m t212tracker.presentation.cli "$@"' bash "$@"
EOF
chmod 755 /usr/local/bin/t212-manage

echo "==> services"
install -m 644 "$APP/deploy/t212-tracker.service" /etc/systemd/system/t212-tracker.service
install -m 644 "$APP/deploy/t212-web.service" /etc/systemd/system/t212-web.service
systemctl daemon-reload
systemctl enable --now t212-tracker.service t212-web.service

echo "==> firewall: SSH stays open, HTTP port 80 is opened"
if command -v ufw >/dev/null 2>&1; then
  ufw allow OpenSSH >/dev/null
  ufw allow 80/tcp >/dev/null
  ufw --force enable >/dev/null || true
fi
# Oracle's Ubuntu images also block with iptables. Insert the rule at the top, above their REJECT rule.
if ! iptables -C INPUT -p tcp --dport 80 -j ACCEPT 2>/dev/null; then
  iptables -I INPUT 1 -p tcp --dport 80 -j ACCEPT
  if command -v netfilter-persistent >/dev/null 2>&1; then netfilter-persistent save; fi
fi

echo
echo "Installed. Next steps:"
echo "  1. In the Oracle console, add an ingress rule for TCP port 80 on this instance's subnet (security list)."
echo "  2. Create a user:     sudo t212-manage create-user <name>"
echo "     Add their keys:    sudo t212-manage set-account <name> ISA   (and INVEST, and set-topic <name>)"
echo "     Or let them do it: they log in and use Settings."
echo "  3. Users open http://<server-ip>/login and log in with the temporary password"
echo "  4. Back up $CONF/master.key somewhere other than this server. Without it, stored keys cannot be read."