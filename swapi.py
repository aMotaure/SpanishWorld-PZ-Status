from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

import collect
import common
import ed25519
import sources


def _text(value: str | None, maximum: int) -> str | None:
    if value is None:
        return None
    cleaned = "".join(character for character in value.strip() if ord(character) >= 32)
    if not cleaned or len(cleaned) > maximum:
        raise ValueError(f"texto invalido; maximo {maximum}")
    return cleaned


def _until(value: str | None, now: dt.datetime | None = None) -> str | None:
    if value is None:
        return None
    hour, minute = (int(part) for part in value.split(":"))
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise ValueError("hora invalida")
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    target = sources.next_restart(now - dt.timedelta(hours=6), [hour])
    local_minute = (target + sources.madrid_offset(target)).minute
    target += dt.timedelta(minutes=minute - local_minute)
    if target <= now:
        target += dt.timedelta(days=1)
    return collect.iso(target)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="swapi.py")
    parser.add_argument("--config", default=str(common.DEFAULT_CONFIG))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("clave")
    commands.add_parser("estado")
    maintenance = commands.add_parser("mantenimiento")
    maintenance.add_argument("mode", choices=("on", "off"))
    maintenance.add_argument("--hasta")
    maintenance.add_argument("--motivo")
    notice = commands.add_parser("aviso")
    notice_sub = notice.add_subparsers(dest="notice_command", required=True)
    add = notice_sub.add_parser("add")
    add.add_argument("id")
    add.add_argument("level", choices=("info", "warn", "critical"))
    add.add_argument("title")
    add.add_argument("body")
    add.add_argument("--hasta")
    add.add_argument("--link")
    remove = notice_sub.add_parser("rm")
    remove.add_argument("id")
    notice_sub.add_parser("list")
    restart = commands.add_parser("reinicio")
    restart.add_argument("--a")
    restart.add_argument("--motivo")
    restart.add_argument("--quitar", action="store_true")
    commands.add_parser("publicar")
    commands.add_parser("probar")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    cfg = common.load_config(args.config)
    state = Path(cfg["state_dir"]).expanduser()
    state.mkdir(parents=True, exist_ok=True)
    if args.command == "clave":
        print(ed25519.ensure_key(Path(cfg["status_key"]).expanduser()))
    elif args.command == "estado":
        path = Path(cfg.get("output_path", Path.home() / "swapi/out/pz-status.json")).expanduser()
        print(path.read_text(encoding="utf-8") if path.exists() else "Sin estado generado")
    elif args.command == "mantenimiento":
        value = {"active": args.mode == "on", "until": _until(args.hasta) if args.mode == "on" else None,
                 "message": _text(args.motivo, 500) if args.mode == "on" else None}
        common.atomic_json(state / "mantenimiento.json", value)
    elif args.command == "aviso":
        path = state / "avisos.json"
        try:
            notices = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            notices = []
        if args.notice_command == "add":
            notice = {"id": _text(args.id, 80), "level": args.level, "title": _text(args.title, 80),
                      "body": _text(args.body, 500), "until": _until(args.hasta),
                      "link": _text(args.link, 80) if args.link else None}
            notices = [item for item in notices if item.get("id") != notice["id"]]
            if len(notices) >= 5:
                raise ValueError("maximo 5 avisos")
            notices.append(notice)
            common.atomic_json(path, notices)
        elif args.notice_command == "rm":
            common.atomic_json(path, [item for item in notices if item.get("id") != args.id])
        else:
            print(json.dumps(notices, ensure_ascii=False, indent=2))
    elif args.command == "reinicio":
        path = state / "reinicio.json"
        if args.quitar:
            common.atomic_json(path, {})
        elif args.a:
            common.atomic_json(path, {"next_at": _until(args.a), "reason": _text(args.motivo, 500)})
        else:
            raise ValueError("usa --a HH:MM o --quitar")
    elif args.command == "publicar":
        collect.run(args.config, dry_run=False, force=True)
    elif args.command == "probar":
        collect.run(args.config, dry_run=True, force=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
