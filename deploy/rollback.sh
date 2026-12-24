#!/bin/bash
# Go back to the original services. Run with sudo. Music and settings are not touched.
[ "$(id -u)" = 0 ] || { echo "run this with sudo"; exit 1; }
systemctl disable --now jellysync.timer jellysync-mirror.timer jellysync-update.timer 2>/dev/null
systemctl stop jellysync.service jellysync-mirror.service jellysync-update.service 2>/dev/null
rm -f /etc/systemd/system/jellysync{,-mirror,-update}.{service,timer}
systemctl daemon-reload
# jellyfin-sync.service stays off: it copied to an Oracle server that no longer exists.
systemctl enable --now ytsync.service
systemctl --no-pager --lines=0 status ytsync.service
