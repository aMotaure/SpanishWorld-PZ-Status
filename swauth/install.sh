#!/bin/sh
set -eu

src_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
install_dir="$HOME/swauth"
mkdir -p "$install_dir"
cp "$src_dir/swauth.py" "$install_dir/swauth.py"
if [ ! -f "$install_dir/swauth.conf" ]; then
    cp "$src_dir/swauth.conf.example" "$install_dir/swauth.conf"
fi
chmod 700 "$install_dir" "$install_dir/swauth.py"

marker="# swauth-managed"
command="flock -n $install_dir/swauth.lock python3 $install_dir/swauth.py --config $install_dir/swauth.conf >>$install_dir/swauth.log 2>&1"
job="* * * * * $command $marker"
boot="@reboot $command $marker"
current=$(crontab -l 2>/dev/null || true)
clean=$(printf '%s\n' "$current" | grep -v "$marker" || true)
printf '%s\n%s\n%s\n' "$clean" "$boot" "$job" | crontab -
echo "Instalado en $install_dir. Revisa swauth.conf antes de iniciarlo."
