#!/bin/bash
# Deploy the newest commit on main by itself: run by agent-spaces-autodeploy.timer every few minutes.
# A commit goes live only if its tests pass; the database is backed up first, and if the new server
# doesn't answer, the old code and the backup come back.
set -uo pipefail
REPO=${AUTODEPLOY_REPO:-https://github.com/andriyshevchenko/agent-spaces}
APP=/opt/agent-spaces
DATA=/var/lib/agent-spaces
STATE=$DATA/autodeploy
mkdir -p "$STATE"
exec 9>"$STATE/lock"; flock -n 9 || exit 0

want=$(git ls-remote "$REPO" refs/heads/main | cut -f1)
[ -n "$want" ] || { echo "can't read $REPO"; exit 1; }
[ "$want" = "$(cat "$STATE/deployed" 2>/dev/null)" ] && exit 0
[ "$want" = "$(cat "$STATE/failed" 2>/dev/null)" ] && exit 0      # tried already; waits for the next commit

echo "deploying $want"
NEW=$(mktemp -d /tmp/agent-spaces-new.XXXXXX)
trap 'rm -rf "$NEW"' EXIT
git clone -q "$REPO" "$NEW/src" && git -C "$NEW/src" checkout -q "$want" || { echo "clone failed"; exit 1; }
if ! (cd "$NEW/src" && timeout 1200 python3 -m unittest discover -s tests > "$STATE/tests.log" 2>&1); then
  echo "$want" > "$STATE/failed"; echo "tests failed for $want; still running $(cat "$STATE/deployed" 2>/dev/null)"
  tail -5 "$STATE/tests.log"; exit 1
fi

TS=$(date +%Y%m%d-%H%M%S)
BACKUP=$DATA/backups/before-deploy-$TS.db
sudo -u spaces python3 -c 'import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close()' \
  "$DATA/spaces.db" "$BACKUP" || { echo "backup failed"; exit 1; }
rm -rf "$APP.prev" && cp -a "$APP" "$APP.prev"
rm -rf "$APP/static" "$APP/prompts" "$APP/docs"
cp -r "$NEW"/src/*.py "$NEW/src/static" "$NEW/src/prompts" "$NEW/src/docs" "$APP/"
chown -R root:root "$APP" && chmod -R a+rX "$APP"
systemctl restart agent-spaces
for i in $(seq 1 15); do
  sleep 2
  if curl -fsS -m 5 http://127.0.0.1:8787/healthz >/dev/null; then
    echo "$want" > "$STATE/deployed"; rm -f "$STATE/failed"
    find "$DATA/backups" -name "before-deploy-*.db" -mtime +14 -delete
    echo "live: $want"; exit 0
  fi
done

echo "the new server doesn't answer: rolling back"
systemctl stop agent-spaces
rm -rf "$APP" && mv "$APP.prev" "$APP"
sudo -u spaces cp "$BACKUP" "$DATA/spaces.db" && rm -f "$DATA/spaces.db-wal" "$DATA/spaces.db-shm"
systemctl start agent-spaces
echo "$want" > "$STATE/failed"
exit 1
