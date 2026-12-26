#!/bin/bash
# Switch from the old services to jellysync. Run with sudo. Undo with deploy/rollback.sh.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run this with sudo"; exit 1; }
here=$(dirname "$(readlink -f "$0")"); app="$here/../jellysync.sh"
owner=$(stat -c %U "$app"); old="ytsync.service jellyfin-sync.service"
as_owner() { sudo -u "$owner" -H "$@"; }

echo "Checking the new setup..."
as_owner "$app" status >/dev/null || [ $? = 1 ]   # 1 only means "nothing has run yet"
systemd-analyze verify "$here"/jellysync*.service "$here"/jellysync*.timer

undo() { echo "Something failed. Going back to the old service."; "$here/rollback.sh"; }
trap undo ERR
systemctl disable --now $old
missing=()  # optional: ids of songs on the playlists that were never downloaded, one per line
[ ! -f "$here/missing-songs.txt" ] || mapfile -t missing < "$here/missing-songs.txt"
as_owner "$app" adopt --missing "${missing[@]}"
install -m 644 "$here"/jellysync*.service "$here"/jellysync*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now jellysync.timer jellysync-update.timer
if grep -q '^\[mirror\]' "$here/../config.toml"; then systemctl enable --now jellysync-mirror.timer; fi
trap - ERR
systemctl start --no-block jellysync.service
echo "Done. See how it is doing with: $(readlink -f "$app") status"
