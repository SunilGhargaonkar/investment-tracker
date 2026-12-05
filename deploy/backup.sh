#!/usr/bin/env bash
# Daily copy of the database, run as root, e.g. from /etc/cron.d:
#   15 3 * * * root /opt/t212-tracker/deploy/backup.sh
# The copy holds encrypted secrets only. The master key is NOT in it: keep that key somewhere else too.
set -euo pipefail
. /etc/t212-tracker/app.env
DEST=/var/backups/t212-tracker
STAMP=$(date +%Y%m%d-%H%M)
mkdir -p "$DEST"
/opt/t212-tracker/.venv/bin/python - "$DB_PATH" "$DEST/tracker-$STAMP.db" <<'PY'
import sqlite3, sys
src, dst = sqlite3.connect(sys.argv[1]), sqlite3.connect(sys.argv[2])
src.backup(dst)  # consistent copy even while the tracker is writing
dst.close(); src.close()
PY
chmod 600 "$DEST/tracker-$STAMP.db"
find "$DEST" -name 'tracker-*.db' -mtime +30 -delete  # keep 30 days
echo "backup written: $DEST/tracker-$STAMP.db"
