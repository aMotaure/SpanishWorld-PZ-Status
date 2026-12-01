#!/usr/bin/env bash
set -euo pipefail

SWAPI_ROOT="${HOME}/swapi"
APP_DIR="${SWAPI_ROOT}/app"
CONFIG="${SWAPI_ROOT}/swapi.conf"
DRY_RUN=""
if [[ "${1:-}" == "--prueba" ]]; then
    DRY_RUN=" --dry-run"
fi

mkdir -p "$SWAPI_ROOT/state" "$SWAPI_ROOT/out" "$SWAPI_ROOT/secrets"
chmod 700 "$SWAPI_ROOT" "$SWAPI_ROOT/state" "$SWAPI_ROOT/out" "$SWAPI_ROOT/secrets"
if [[ ! -f "$CONFIG" ]]; then
    cp "$APP_DIR/swapi.conf.example" "$CONFIG"
    chmod 600 "$CONFIG"
fi
python3 "$APP_DIR/swapi.py" --config "$CONFIG" clave

MARKER="# spanishworld-swapi"
LINE="* * * * * python3 $APP_DIR/collect.py --config $CONFIG$DRY_RUN >/dev/null 2>&1 $MARKER"
CURRENT="$(crontab -l 2>/dev/null || true)"
FILTERED="$(printf '%s\n' "$CURRENT" | grep -Fv "$MARKER" || true)"
printf '%s\n%s\n' "$FILTERED" "$LINE" | sed '/^[[:space:]]*$/d' | crontab -
