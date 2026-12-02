from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import re
import time
import urllib.request
from pathlib import Path

import a2s
import common
import ed25519
import publish_git
import sources


UTC = dt.timezone.utc
ACCOUNT_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def iso(value: dt.datetime) -> str:
    return value.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def make_payload(*, seq: int, issued_at: dt.datetime, server: dict, restart: dict,
                 maintenance: dict, mods: dict, notices: list[dict]) -> dict:
    return {"schema": 1, "seq": seq, "issued_at": iso(issued_at), "server": server,
            "restart": restart, "maintenance": maintenance, "mods": mods, "notices": notices}


def make_envelope(payload: dict, key_id: str, seed: bytes) -> dict:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return {"format": "sw-status/1", "key_id": key_id, "payload": text,
            "sig": ed25519.signature_b64(ed25519.sign_status(seed, text.encode("utf-8")))}


def materially_changed(old: dict, new: dict) -> bool:
    def stable(value: dict) -> dict:
        result = copy.deepcopy(value)
        result.pop("seq", None)
        result.pop("issued_at", None)
        result.get("server", {}).pop("players", None)
        return result
    return stable(old) != stable(new)


def _wipe(value: object) -> str | None:
    text = str(value or "")
    return iso(dt.datetime.fromtimestamp(int(text), UTC)) if text.isdigit() and int(text) > 0 else None


def _read_json(path: Path, default: object) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return default


def _sequence(path: Path, now: int) -> int:
    try:
        previous = int(path.read_text(encoding="ascii"))
    except (OSError, ValueError):
        previous = 0
    value = max(now, previous + 1)
    common.atomic_write(path, f"{value}\n".encode("ascii"))
    return value


def account_url(cfg: dict, state: Path, now: dt.datetime) -> str | None:
    try:
        text = Path(cfg.get("tunnel_log", "~/swauth/tunnel.log")).expanduser().read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return None
    matches = ACCOUNT_URL_RE.findall(text)
    if not matches:
        return None
    url = matches[-1]
    cache_path = state / "account_url.json"
    cache = _read_json(cache_path, {})
    stamp = int(now.timestamp())
    try:
        verified_at = int(cache.get("verified_at", 0)) if isinstance(cache, dict) else 0
    except (TypeError, ValueError):
        verified_at = 0
    if (isinstance(cache, dict) and cache.get("url") == url and
            stamp - verified_at < 600):
        return url
    try:
        request = urllib.request.Request(url + "/v1/salud", headers={"User-Agent": "SWAPI"})
        with urllib.request.urlopen(request, timeout=4) as response:
            value = json.loads(response.read(2049).decode("utf-8"))
        if not isinstance(value, dict) or value.get("ok") is not True:
            return None
    except (OSError, ValueError, UnicodeError, json.JSONDecodeError):
        return None
    common.atomic_json(cache_path, {"url": url, "verified_at": stamp})
    return url


def _load_control(state: Path, now: dt.datetime) -> tuple[dict, list[dict], dict | None]:
    maintenance = _read_json(state / "mantenimiento.json", {"active": False, "until": None, "message": None})
    if not isinstance(maintenance, dict):
        maintenance = {"active": False, "until": None, "message": None}
    notices = _read_json(state / "avisos.json", [])
    if not isinstance(notices, list):
        notices = []
    notices = [notice for notice in notices if isinstance(notice, dict) and
               (not notice.get("until") or notice["until"] > iso(now))][:5]
    manual = _read_json(state / "reinicio.json", None)
    return maintenance, notices, manual if isinstance(manual, dict) else None


def gather(cfg: dict, now: dt.datetime | None = None) -> dict:
    now = (now or dt.datetime.now(UTC)).astimezone(UTC)
    state = Path(cfg["state_dir"]).expanduser()
    root = Path(cfg["instance_root"])
    ini = sources.read_ini(root / cfg.get("server_ini", "Zomboid/Server/SpanishWorld.ini"))
    acf_path = root / cfg.get("workshop_acf", "steamapps/workshop/appworkshop_108600.acf")
    installed = sources.read_acf(acf_path)
    process = sources.find_pz_process(cfg.get("proc_root", "/proc"), cfg.get("instance_name", "ProjectZomboid01"),
                                     cfg.get("server_name", "SpanishWorld"))
    info = a2s.info(cfg["query_host"], int(cfg["query_port"]), float(cfg.get("query_timeout_s", 2.5)))
    rules = a2s.rules(cfg["query_host"], int(cfg["query_port"]), float(cfg.get("query_timeout_s", 2.5))) or {}
    maintenance, notices, manual = _load_control(state, now)
    loaded = _read_json(state / "cargado.json", {})
    since = iso(process.since) if process else None
    if process and (not isinstance(loaded, dict) or loaded.get("loaded_at") != since or not loaded.get("final")):
        loaded = {"loaded_at": since, "items": installed, "final": bool(info)}
        common.atomic_json(state / "cargado.json", loaded)
    if not isinstance(loaded, dict) or not loaded.get("loaded_at"):
        loaded = {"loaded_at": iso(now), "items": installed}
    workshop_cache = _read_json(state / "workshop.json", {})
    due = not isinstance(workshop_cache, dict) or now.timestamp() - workshop_cache.get("checked", 0) >= int(
        cfg.get("unlisted_check_every_s", 600))
    if due:
        try:
            current = sources.workshop_updated(ini["workshop_items"])
            workshop_cache = {"checked": int(now.timestamp()), "items": current}
            common.atomic_json(state / "workshop.json", workshop_cache)
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            pass
    current = workshop_cache.get("items", {}) if isinstance(workshop_cache, dict) else {}
    loaded_items = loaded.get("items", {}) if isinstance(loaded, dict) else {}
    items = {item: [int(loaded_items.get(item, installed.get(item, 0))), int(current.get(item, installed.get(item, 0)))]
             for item in ini["workshop_items"]}
    pending = [item for item, versions in items.items() if versions[1] - versions[0] > 120]
    hours = [int(value) for value in cfg["schedule"]["hours"]]
    scheduled = sources.next_restart(now, hours)
    restart = {"next_at": iso(scheduled), "kind": "scheduled", "reason": None,
               "schedule": {"tz": "Europe/Madrid", "hours": hours}}
    if manual and isinstance(manual.get("next_at"), str) and manual["next_at"] > iso(now):
        restart.update(next_at=manual["next_at"], kind="manual", reason=manual.get("reason"))
    if maintenance.get("active"):
        state_name = "maintenance"
    elif info:
        state_name = "up"
    elif process:
        state_name = "starting"
    elif sources.in_restart_window(now, hours):
        state_name = "restarting"
    else:
        state_name = "down"
    server = {"state": state_name, "since": since or iso(now), "players": info.players if info else 0,
              "max_players": info.max_players if info else ini["max_players"],
              "game_version": rules.get("version", rules.get("gameversion", "desconocida"))[:40],
              "mod_count": int(rules.get("modCount", ini["mod_count"])), "open": ini["open"],
              "last_wipe": _wipe(rules.get("lastWipe")) or cfg.get("last_wipe")}
    checked = dt.datetime.fromtimestamp(int(workshop_cache.get("checked", now.timestamp())), UTC) if isinstance(
        workshop_cache, dict) else now
    payload = make_payload(seq=0, issued_at=now, server=server, restart=restart,
                           maintenance={"active": bool(maintenance.get("active")), "until": maintenance.get("until"),
                                        "message": maintenance.get("message")},
                           mods={"checked_at": iso(checked), "loaded_at": loaded["loaded_at"],
                                 "pending": pending, "items": items}, notices=notices)
    public_url = account_url(cfg, state, now)
    if public_url:
        payload["account_url"] = public_url
    return payload


def run(config_path: str, dry_run: bool = False, force: bool = False) -> Path:
    cfg = common.load_config(config_path)
    state = Path(cfg["state_dir"]).expanduser()
    output = Path(cfg["output_path"]).expanduser()
    previous = _read_json(state / "ultimo_payload.json", {})
    payload = gather(cfg)
    now = int(time.time())
    payload["seq"] = _sequence(state / "seq", now)
    payload["issued_at"] = iso(dt.datetime.now(UTC))
    metadata = _read_json(state / "publicacion.json", {})
    last_publish = int(metadata.get("at", 0)) if isinstance(metadata, dict) else 0
    last_players = metadata.get("players") if isinstance(metadata, dict) else None
    publish = force or materially_changed(previous if isinstance(previous, dict) else {}, payload)
    publish = publish or (payload["server"]["players"] != last_players and now - last_publish >= 300)
    publish = publish or now - last_publish >= 300
    key = Path(cfg["status_key"]).expanduser().read_bytes()
    envelope = make_envelope(payload, cfg.get("key_id", "st1"), key)
    common.atomic_json(output, envelope, 0o600)
    if publish and not dry_run:
        publish_git.publish(output, cfg["git"])
        common.atomic_json(state / "ultimo_payload.json", payload)
        common.atomic_json(state / "publicacion.json", {"at": now, "players": payload["server"]["players"]})
    return output


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=str(common.DEFAULT_CONFIG))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    cfg = common.load_config(args.config)
    with common.flock(cfg.get("lock_path", str(Path.home() / "swapi" / ".lock"))) as acquired:
        if acquired:
            run(args.config, args.dry_run, args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
