from __future__ import annotations

import argparse
import json
import os
import urllib.request

from swauth import load_config, run_death_wall


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=os.path.expanduser("~/swauth/swauth.conf"))
    args = parser.parse_args()
    config = load_config(args.config)
    secret = os.path.expanduser("~/swauth/secrets/discord_muertes")
    if not os.path.isfile(secret):
        return 0
    webhook = open(secret, encoding="utf-8").read().strip()
    if not webhook.startswith("https://"):
        return 0
    values = {}
    with open(args.config, encoding="utf-8") as source:
        for line in source:
            key, sep, value = line.strip().partition("=")
            if sep: values[key.strip().lower()] = value.strip()
    pattern = values.get("death_regex", r"\]\s+user\s+(?P<player>.{1,48}?)\s+died at\s+\(")
    state = os.path.expanduser(values.get("death_state", "~/swauth/deaths-state.json"))

    def send(payload):
        request = urllib.request.Request(webhook, json.dumps(payload).encode(), method="POST",
                                         headers={"Content-Type": "application/json", "User-Agent": "SWAuth"})
        with urllib.request.urlopen(request, timeout=8):
            pass

    return 0 if run_death_wall(config.logs, state, pattern, send) >= 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
