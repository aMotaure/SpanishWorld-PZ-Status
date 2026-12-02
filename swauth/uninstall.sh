#!/bin/sh
set -eu

install_dir="$HOME/swauth"
marker="# swauth-managed"
current=$(crontab -l 2>/dev/null || true)
printf '%s\n' "$current" | grep -v "$marker" | crontab - || true
pkill -f "python3 $install_dir/swauth.py --config $install_dir/swauth.conf" 2>/dev/null || true
pkill -f "$install_dir/cloudflared tunnel --no-autoupdate" 2>/dev/null || true
echo "Vigilancia desinstalada. Los ficheros se conservan en $install_dir."
