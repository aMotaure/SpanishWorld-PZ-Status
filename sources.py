from __future__ import annotations

import datetime as dt
import json
import os
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path


UTC = dt.timezone.utc
STEAM_API = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"
STEAM_PAGE = "https://steamcommunity.com/sharedfiles/filedetails/?id={}"
MONTHS = {name: index for index, name in enumerate(
          ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    since: dt.datetime


def read_ini(path: str | Path) -> dict:
    values: dict[str, str] = {}
    with open(path, encoding="utf-8-sig", errors="replace") as handle:
        for raw in handle:
            line = raw.strip()
            if line and not line.startswith(("#", ";")) and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip().lower()] = value.strip()
    workshop = [item for item in values.get("workshopitems", "").split(";") if item.isdigit()]
    mods = [item for item in values.get("mods", "").split(";") if item]
    return {"workshop_items": workshop, "mod_count": len(mods),
            "open": values.get("open", "1") not in {"0", "false", "False"},
            "max_players": int(values.get("maxplayers", "0") or 0)}


def read_acf(path: str | Path) -> dict[str, int]:
    text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    return {match.group(1): int(match.group(2)) for match in re.finditer(
        r'"(\d+)"\s*\{[^{}]*?"timeupdated"\s*"(\d+)"[^{}]*?\}', text, re.DOTALL)}


def find_pz_process(proc_root: str | Path = "/proc", instance: str = "ProjectZomboid01",
                    server_name: str = "SpanishWorld") -> ProcessInfo | None:
    proc = Path(proc_root)
    boot = dt.datetime.now(UTC)
    try:
        uptime = float((proc / "uptime").read_text(encoding="ascii").split()[0])
        boot -= dt.timedelta(seconds=uptime)
    except (OSError, ValueError, IndexError):
        boot = dt.datetime.fromtimestamp(0, UTC)
    ticks = 100
    try:
        ticks = int(os.sysconf("SC_CLK_TCK"))
    except (AttributeError, OSError, ValueError):
        pass
    for entry in sorted(proc.iterdir(), key=lambda item: int(item.name) if item.name.isdigit() else -1):
        if not entry.name.isdigit():
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes().decode("utf-8", "replace")
            args = cmdline.split("\0")
            in_instance = f"/instances/{instance}/" in cmdline.replace("\\", "/")
            named = any(a == "-servername" and i + 1 < len(args) and args[i + 1] == server_name
                        for i, a in enumerate(args))
            if "zombie.network.GameServer" not in args or not (in_instance or named):
                continue
            fields = (entry / "stat").read_text(encoding="ascii").rsplit(")", 1)[1].split()
            start_ticks = int(fields[19])
            return ProcessInfo(int(entry.name), boot + dt.timedelta(seconds=start_ticks / ticks))
        except (OSError, ValueError, IndexError):
            continue
    return None


def madrid_offset(value: dt.datetime) -> dt.timedelta:
    value = value.astimezone(UTC)
    def last_sunday(month: int) -> int:
        last = dt.date(value.year, month + 1, 1) - dt.timedelta(days=1) if month < 12 else dt.date(value.year, 12, 31)
        return last.day - (last.weekday() + 1) % 7
    start = dt.datetime(value.year, 3, last_sunday(3), 1, tzinfo=UTC)
    end = dt.datetime(value.year, 10, last_sunday(10), 1, tzinfo=UTC)
    return dt.timedelta(hours=2 if start <= value < end else 1)


def next_restart(now: dt.datetime, hours: list[int]) -> dt.datetime:
    now = now.astimezone(UTC)
    local = (now + madrid_offset(now)).replace(tzinfo=None)
    for delta in range(3):
        day = local.date() + dt.timedelta(days=delta)
        for hour in sorted(set(hours)):
            target = dt.datetime.combine(day, dt.time(hour))
            for offset in (1, 2):
                candidate = (target - dt.timedelta(hours=offset)).replace(tzinfo=UTC)
                if candidate > now and candidate + madrid_offset(candidate) == target.replace(tzinfo=UTC):
                    return candidate
    raise ValueError("horario vacio")


def in_restart_window(now: dt.datetime, hours: list[int]) -> bool:
    previous = next_restart(now - dt.timedelta(hours=7), hours)
    return previous - dt.timedelta(minutes=15) <= now <= previous + dt.timedelta(minutes=10)


def _get(url: str, data: bytes | None = None, limit: int = 3 * 1024 * 1024) -> bytes:
    request = urllib.request.Request(url, data=data,
                                     headers={"User-Agent": "SpanishWorldStatus", "Accept-Language": "en-US"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.read(limit)


def _pacific_offset(value: dt.datetime) -> int:
    def sunday(month: int, n: int) -> dt.datetime:
        first = dt.datetime(value.year, month, 1)
        return first + dt.timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))
    return -7 if sunday(3, 2).replace(hour=2) <= value < sunday(11, 1).replace(hour=2) else -8


def parse_page_date(text: str, now: dt.datetime | None = None) -> int | None:
    match = re.match(r"\s*(\d{1,2}) ([A-Z][a-z]{2})(?:, (\d{4}))? @ (\d{1,2}):(\d{2})(am|pm)\s*$", text)
    if not match or match.group(2) not in MONTHS:
        return None
    now = now or dt.datetime.now(UTC).replace(tzinfo=None)
    hour = int(match.group(4)) % 12 + (12 if match.group(6) == "pm" else 0)
    value = dt.datetime(int(match.group(3) or now.year), MONTHS[match.group(2)], int(match.group(1)), hour,
                        int(match.group(5)))
    utc = value - dt.timedelta(hours=_pacific_offset(value))
    if not match.group(3) and utc > now + dt.timedelta(days=2):
        utc = utc.replace(year=utc.year - 1)
    return int(utc.replace(tzinfo=UTC).timestamp())


def workshop_updated(ids: list[str]) -> dict[str, int]:
    result: dict[str, int] = {}
    hidden: list[str] = []
    for start in range(0, len(ids), 100):
        chunk = ids[start:start + 100]
        body = urllib.parse.urlencode({"itemcount": len(chunk), **{
            f"publishedfileids[{index}]": item for index, item in enumerate(chunk)}}).encode()
        data = json.loads(_get(STEAM_API, body).decode("utf-8"))
        for detail in data.get("response", {}).get("publishedfiledetails", []):
            item = str(detail.get("publishedfileid", ""))
            if detail.get("result") == 1 and detail.get("time_updated"):
                result[item] = int(detail["time_updated"])
            elif item.isdigit():
                hidden.append(item)
    for item in hidden:
        try:
            html = _get(STEAM_PAGE.format(item)).decode("utf-8", "replace")
            dates = [value for value in re.findall(r'detailsStatRight">([^<]+)<', html) if "@" in value]
            updated = parse_page_date(dates[-1]) if dates else None
            if updated:
                result[item] = updated
        except (OSError, ValueError, IndexError):
            continue
    return result
