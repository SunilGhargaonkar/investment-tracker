#!/usr/bin/env bash
# Update an existing install from this clone. Keeps data, keys and the virtualenv.
#     git pull && sudo bash deploy/update.sh
# Database changes are applied automatically when the services restart.
set -euo pipefail
if [[ $EUID -ne 0 ]]; then echo "Run with sudo."; exit 1; fi
REPO="$(cd "$(dirname "$0")/.." && pwd)"
APP=/opt/t212-tracker
(cd "$REPO" && tar --exclude=.git --exclude=.venv --exclude='*.db' --exclude='.env' \
    --exclude=public-release --exclude=.idea --exclude=.claude --exclude=__pycache__ -cf - .) | tar -xf - -C "$APP"
"$APP/.venv/bin/pip" install -q -r "$APP/requirements.txt"
# files from the single-file layout that the package replaced
rm -f "$APP"/tracker.py "$APP"/dashboard.py "$APP"/store.py "$APP"/vault.py "$APP"/web.py \
      "$APP"/manage.py "$APP"/history.py "$APP"/analytics.py
chown -R root:root "$APP"
# the owner command points at the package now
cat > /usr/local/bin/t212-manage <<'EOF'
#!/usr/bin/env bash
# Runs the owner commands as the service user with the app's settings, e.g.  t212-manage create-user alice
exec sudo -u t212 bash -c 'set -a; . /etc/t212-tracker/app.env; set +a; cd /opt/t212-tracker && exec .venv/bin/python -m t212tracker.presentation.cli "$@"' bash "$@"
EOF
chmod 755 /usr/local/bin/t212-manage
# the service files may have changed too
install -m 644 "$APP/deploy/t212-tracker.service" /etc/systemd/system/t212-tracker.service
install -m 644 "$APP/deploy/t212-web.service" /etc/systemd/system/t212-web.service
systemctl daemon-reload
systemctl restart t212-tracker t212-web
systemctl --no-pager --lines=0 status t212-tracker t212-web || true
