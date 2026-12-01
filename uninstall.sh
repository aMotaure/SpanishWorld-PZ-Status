#!/usr/bin/env bash
set -euo pipefail

MARKER="# spanishworld-swapi"
CURRENT="$(crontab -l 2>/dev/null || true)"
printf '%s\n' "$CURRENT" | grep -Fv "$MARKER" | crontab - || true
