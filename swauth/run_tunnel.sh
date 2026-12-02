#!/bin/sh
set -eu

install_dir="$HOME/swauth"
log="$install_dir/tunnel.log"
: > "$log"
exec "$install_dir/cloudflared" tunnel --no-autoupdate --url http://127.0.0.1:8765 >>"$log" 2>&1
