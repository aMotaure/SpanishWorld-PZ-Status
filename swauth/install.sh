#!/bin/sh
set -eu

src_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
install_dir="$HOME/swauth"
mkdir -p "$install_dir"
cp "$src_dir/swauth.py" "$install_dir/swauth.py"
cp "$src_dir/death_wall.py" "$install_dir/death_wall.py"
cp "$src_dir/run_tunnel.sh" "$install_dir/run_tunnel.sh"
if [ ! -f "$install_dir/swauth.conf" ]; then
    cp "$src_dir/swauth.conf.example" "$install_dir/swauth.conf"
fi
while IFS= read -r line; do
    case "$line" in ''|'#'*) continue ;; esac
    key=${line%%=*}
    grep -q "^${key}=" "$install_dir/swauth.conf" || printf '%s\n' "$line" >> "$install_dir/swauth.conf"
done < "$src_dir/swauth.conf.example"
chmod 700 "$install_dir" "$install_dir/swauth.py" "$install_dir/run_tunnel.sh"
chmod 700 "$install_dir/death_wall.py"

pkill -f "$install_dir/swauth.py" 2>/dev/null || true

marker="# swauth-managed"
command="flock -n $install_dir/swauth.lock python3 $install_dir/swauth.py --config $install_dir/swauth.conf >>$install_dir/swauth.log 2>&1"
job="* * * * * $command $marker"
boot="@reboot $command $marker"
tunnel_command="flock -n $install_dir/swauth-tunnel.lock $install_dir/run_tunnel.sh"
tunnel_boot="@reboot $tunnel_command $marker"
tunnel_job="* * * * * test ! -f $install_dir/tunnel.log || test \$(wc -c <$install_dir/tunnel.log) -le 1048576 || : >$install_dir/tunnel.log; $tunnel_command $marker"
death_job="*/5 * * * * flock -n $install_dir/death-wall.lock python3 $install_dir/death_wall.py --config $install_dir/swauth.conf >>$install_dir/death-wall.log 2>&1 $marker"
current=$(crontab -l 2>/dev/null || true)
clean=$(printf '%s\n' "$current" | grep -v "$marker" || true)
printf '%s\n%s\n%s\n%s\n%s\n%s\n' "$clean" "$boot" "$job" "$tunnel_boot" "$tunnel_job" "$death_job" | crontab -
nohup sh -c "$command" >/dev/null 2>&1 &
echo "Instalado y reiniciado en $install_dir."
