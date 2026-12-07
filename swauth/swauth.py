from __future__ import annotations

import argparse
import collections
import hashlib
import contextlib
import dataclasses
import datetime
import hmac
import ipaddress
import json
import os
import re
import socket
import sqlite3
from xml.etree import ElementTree
import sys
import threading
import time
import urllib.parse
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


@dataclasses.dataclass(frozen=True)
class Config:
    database: str
    logs: str
    world: str
    host: str = "127.0.0.1"
    port: int = 8765
    max_body: int = 2048
    socket_timeout: float = 5.0
    cache_seconds: int = 600
    mods_database: str = os.path.expanduser("~/swauth/mods.db")
    ini: str = ""
    min_hours: float = 50.0
    staff: tuple[str, ...] = ("Motta",)
    pzrank: str = ""
    community_database: str = os.path.expanduser("~/swauth/community.db")
    norms: str = os.path.expanduser("~/swauth/normas.md")
    gallery: bool = False
    ranking_excluded: tuple[str, ...] = ()
    swp_export: str = ""
    season_start: str = ""
    youtube_channel: str = ""
    news_file: str = os.path.expanduser("~/swauth/novedades.json")


def load_config(path: str) -> Config:
    values: dict[str, str] = {}
    with open(path, encoding="utf-8") as source:
        for raw in source:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            key, separator, value = line.partition("=")
            if not separator:
                raise ValueError(f"línea de configuración inválida: {line}")
            values[key.strip().lower()] = value.strip()
    return Config(
        database=values["database"], logs=values["logs"], world=values["world"],
        host="127.0.0.1", port=int(values.get("port", "8765")),
        max_body=int(values.get("max_body", "2048")),
        socket_timeout=float(values.get("socket_timeout", "5")),
        cache_seconds=int(values.get("cache_seconds", "600")),
        mods_database=os.path.expanduser(values.get("mods_database", "~/swauth/mods.db")),
        ini=values.get("ini", ""), min_hours=float(values.get("min_hours", "50")),
        staff=tuple(x.strip() for x in values.get("staff", "Motta").split(",") if x.strip()),
        pzrank=os.path.expanduser(values.get("pzrank", "")),
        season_start=values.get("season_start", ""),
        youtube_channel=values.get("youtube_channel", ""),
        news_file=os.path.expanduser(values.get("news_file", "~/swauth/novedades.json")),
        community_database=os.path.expanduser(values.get("community_database", "~/swauth/community.db")),
        norms=os.path.expanduser(values.get("norms", "~/swauth/normas.md")),
        gallery=values.get("gallery", "false").casefold() == "true",
        ranking_excluded=tuple(x.strip() for x in values.get("ranking_excluded", values.get("staff", "Motta")).split(",") if x.strip()),
        swp_export=os.path.expanduser(values.get("swp_export", "")),
    )


CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
WORKSHOP_RE = re.compile(r"^(?:\d+|https://steamcommunity\.com/(?:sharedfiles|workshop)/filedetails/\?id=\d+(?:&[^\s]*)?)$")


def _metric(player, *path):
    value = player.get("global", {})
    for key in path:
        value = value.get(key, {}) if isinstance(value, dict) else 0
    return float(value) if isinstance(value, (int, float)) else 0.0


class CommunityStore:
    METRIC_KEYS = ("zombis", "horas_sobrevividas", "muertes", "distancia_km", "tiempo_jugado_horas")
    RANK_KEYS = METRIC_KEYS + ("nivel_total", "mejor_racha", "mutantes", "bandidos", "bajas_arma", "mayor_pez")

    def __init__(self, database, pzrank, excluded, cache_seconds=300, swp_export="", logs="", season_start=""):
        self.database, self.swp_export, self.logs = database, swp_export, logs
        self.season_start = season_start
        self.excluded = {x.casefold() for x in excluded}
        self.cache_seconds, self.cached_at, self.cached_players = cache_seconds, 0.0, []
        Path(database).parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(database)) as con, con:
            con.executescript("""
            CREATE TABLE IF NOT EXISTS profile_visibility(identity TEXT PRIMARY KEY, visible INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS clothes_visibility(identity TEXT PRIMARY KEY, visible INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS gallery(id INTEGER PRIMARY KEY, title TEXT NOT NULL, url TEXT NOT NULL, created_at TEXT NOT NULL);
            """)

    def players(self):
        if self.cached_at and time.monotonic() - self.cached_at < self.cache_seconds:
            return self.cached_players
        players = {}
        if self.logs and self.season_start:
            for name, stats in season_stats(self.logs, self.season_start).items():
                players[name.casefold()] = {"jugador": name, "tiempo_jugado_horas": round(stats["seconds"] / 3600, 2),
                                            "muertes": stats["deaths"]}
        if self.logs and self.season_start:
            for key, data in perk_stats(self.logs, self.season_start).items():
                player = players.setdefault(key, {"jugador": data["name"]})
                player["perks"] = data["perks"]
                player["horas_sobrevividas"] = float(data["hours"])
        for row in self._export_rows():
            key = row["usuario"].casefold()
            player = players.setdefault(key, {"jugador": row["usuario"]})
            season = row.get("temporada")
            if isinstance(season, dict):
                for field, source in (("zombis", "zombis"), ("distancia_km", "km"), ("horas_sobrevividas", "vivo")):
                    value = season.get(source)
                    if isinstance(value, (int, float)) and (value or field != "horas_sobrevividas"):
                        player[field] = round(float(value), 2)
                for field, source in (("zombis", "zombis"), ("distancia_km", "km")):
                    value = row.get(source)
                    if isinstance(value, (int, float)) and value > player.get(field, 0):
                        player[field] = round(float(value), 2)
            player["extra"] = row
        for player in players.values():
            player.update(self._extra_stats(player))
        self.cached_players = list(players.values())
        self.cached_at = time.monotonic()
        return self.cached_players

    def _extra_stats(self, player):
        row = player.get("extra") or {}
        perks = player.get("perks") or row.get("perks") or {}
        pez, arma = row.get("mayorPez"), row.get("armaFav")
        values = {
            "nivel_total": sum(v for v in perks.values() if isinstance(v, (int, float))) if isinstance(perks, dict) else 0,
            "mejor_racha": row.get("vivoMax"), "mutantes": row.get("mutantes"), "bandidos": row.get("bandidos"),
            "bajas_arma": arma.get("bajas") if isinstance(arma, dict) else 0,
            "mayor_pez": pez.get("cm") if isinstance(pez, dict) else 0,
        }
        return {k: round(float(v), 1) for k, v in values.items() if isinstance(v, (int, float)) and v > 0}

    def _export_rows(self):
        if not self.swp_export:
            return []
        try:
            raw = json.loads(Path(self.swp_export).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(raw, dict) or raw.get("schema") != 1 or not isinstance(raw.get("players"), list):
            return []
        return [r for r in raw["players"] if isinstance(r, dict) and isinstance(r.get("usuario"), str) and r["usuario"]]

    @staticmethod
    def _weapon(value):
        if not isinstance(value, dict) or not value.get("n"):
            return None
        return {"nombre": str(value.get("n"))[:80], "bajas": int(value.get("bajas", 0))}

    def _positions(self, name):
        positions = {}
        for key, board in self.ranking(name)["categorias"].items():
            if board["yo"]:
                positions[key] = {"posicion": board["yo"]["posicion"], "total": board["total"]}
        return positions

    @staticmethod
    def _number(value, low, high, default):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            return default
        return value

    def _worn(self, item):
        out = {"id": re.sub(r"[^\w.\-]", "", str(item.get("id", "")))[:80], "n": str(item.get("n", ""))[:80],
               "tc": int(self._number(item.get("tc"), -1, 255, -1)), "bt": int(self._number(item.get("bt"), -1, 255, -1))}
        if all(k in item for k in ("r", "g", "b")):
            out["tinte"] = [round(float(self._number(item[k], 0, 1, 1)), 3) for k in ("r", "g", "b")]
        return out

    def _look(self, look):
        if not isinstance(look, dict):
            return None
        return {"f": look.get("f") is True, "piel": int(self._number(look.get("piel"), 0, 20, 0)),
                "pelo": str(look.get("pelo", ""))[:60], "barba": str(look.get("barba", ""))[:60],
                "tinte": [round(float(self._number(look.get(k), 0, 1, 1)), 3) for k in ("r", "g", "b")]}

    def profile(self, name):
        player = next((p for p in self.players() if p["jugador"].casefold() == name.casefold()), None)
        if not player:
            return None
        result = {"jugador": re.sub(r"[\x00-\x1f<>]", "", player["jugador"])[:48]}
        for key in self.METRIC_KEYS:
            if key in player:
                result[key] = player[key]
        if "perks" in player:
            result["perks"] = player["perks"]
        extra = player.get("extra")
        if extra:
            result.update({
                "titulo": str(extra.get("titulo", ""))[:80], "descripcion": str(extra.get("descripcion", ""))[:300],
                "faccion": str(extra.get("faccion", ""))[:80],
                "profesion": str(extra.get("profesion", ""))[:60],
                "rasgos": [str(x)[:60] for x in extra.get("rasgos") or [] if isinstance(x, str)][:40],
                "ropa": [str(x.get("n", ""))[:80] for x in extra.get("ropa") or [] if isinstance(x, dict)][:80],
                "arma_favorita": self._weapon(extra.get("armaFav")),
                "prendas": [self._worn(x) for x in extra.get("ropa") or [] if isinstance(x, dict)][:80],
                "aspecto": self._look(extra.get("aspecto")),
                "equipo": [{"id": re.sub(r"[^\w.\-]", "", str(x.get("id", "")))[:80],
                            "donde": re.sub(r"[^\w .\-]", "", str(x.get("donde", "")))[:60]}
                           for x in extra.get("equipo") or [] if isinstance(x, dict)][:12],
            })
        if extra and "perks" not in result:
            result["perks"] = extra.get("perks", {})
        result["puestos"] = self._positions(player["jugador"])
        return result

    def ranking(self, own_name):
        categories = {}
        players = [p for p in self.players() if p["jugador"].casefold() not in self.excluded]
        for key in self.RANK_KEYS:
            rows = sorted(((p["jugador"], p[key]) for p in players if p.get(key)), key=lambda x: (-x[1], x[0].casefold()))
            if not rows:
                continue
            ranked = [{"posicion": i + 1, "jugador": n, "valor": v} for i, (n, v) in enumerate(rows)]
            own = next((row for row in ranked if row["jugador"].casefold() == own_name.casefold()), None)
            if own is None and own_name.casefold() in self.excluded:
                mine = next((p for p in self.players() if p["jugador"].casefold() == own_name.casefold()), None)
                if mine and mine.get(key):
                    ahead = sum(1 for _, value in rows if value > mine[key])
                    own = {"posicion": ahead + 1, "jugador": mine["jugador"], "valor": mine[key]}
            categories[key] = {"top": ranked[:100], "yo": own, "total": len(ranked)}
        return {"categorias": categories}

    def visible(self, identity):
        with contextlib.closing(sqlite3.connect(self.database)) as con:
            row = con.execute("SELECT visible FROM profile_visibility WHERE identity=?", (identity,)).fetchone()
        return row is None or bool(row[0])

    def set_visible(self, identity, visible):
        with contextlib.closing(sqlite3.connect(self.database)) as con, con:
            con.execute("INSERT INTO profile_visibility VALUES(?,?) ON CONFLICT(identity) DO UPDATE SET visible=excluded.visible", (identity, int(visible)))

    BODY = re.compile(r"spncharcustom|muscle|slopface|hair|beard|stubble|detail_|tattoo|tatuaje|deadink|bodygrime|makeup|bandage|zeddmg|wound|scar(?!f)|^toc\.", re.I)

    def clothes_visible(self, identity):
        with contextlib.closing(sqlite3.connect(self.database)) as con:
            row = con.execute("SELECT visible FROM clothes_visibility WHERE identity=?", (identity,)).fetchone()
        return row is None or bool(row[0])

    def set_clothes_visible(self, identity, visible):
        with contextlib.closing(sqlite3.connect(self.database)) as con, con:
            con.execute("INSERT INTO clothes_visibility VALUES(?,?) ON CONFLICT(identity) DO UPDATE SET visible=excluded.visible", (identity, int(visible)))

    def profile_for(self, target, own):
        """Las estadisticas se ven siempre; solo la ropa es opcional. None: no existe."""
        profile = self.profile(target)
        if profile is None:
            return None
        if not (own or self.clothes_visible(target.casefold())):
            for key in ("ropa", "prendas"):
                if profile.get(key):
                    profile[key] = [x for x in profile[key] if self.BODY.search(str(x.get("id", "") if isinstance(x, dict) else x))]
            profile.pop("equipo", None)
        return profile

    def gallery_list(self):
        with contextlib.closing(sqlite3.connect(self.database)) as con:
            return [{"id": r[0], "titulo": r[1], "url": r[2], "fecha": r[3]} for r in con.execute("SELECT id,title,url,created_at FROM gallery ORDER BY id DESC")]

    def gallery_add(self, title, url):
        with contextlib.closing(sqlite3.connect(self.database)) as con, con:
            return con.execute("INSERT INTO gallery(title,url,created_at) VALUES(?,?,?)", (title, url, datetime.datetime.now().isoformat())).lastrowid

    def gallery_delete(self, item_id):
        with contextlib.closing(sqlite3.connect(self.database)) as con, con:
            con.execute("DELETE FROM gallery WHERE id=?", (item_id,))


class ModsStore:
    def __init__(self, path: str, ini: str):
        self.path, self.ini = path, ini
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        con = self.connect()
        try:
            con.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS mods(id INTEGER PRIMARY KEY, workshop_id TEXT UNIQUE, titulo TEXT, url TEXT,
              preview_url TEXT, subs INTEGER DEFAULT 0, tags TEXT DEFAULT '[]', build TEXT DEFAULT '', estado TEXT DEFAULT 'pendiente',
              motivo TEXT DEFAULT '', autor TEXT, identidad TEXT, fecha TEXT);
            CREATE TABLE IF NOT EXISTS votos(mod_id INTEGER, identidad TEXT, voto INTEGER, PRIMARY KEY(mod_id, identidad));
            CREATE TABLE IF NOT EXISTS comentarios(id INTEGER PRIMARY KEY, mod_id INTEGER, identidad TEXT, autor TEXT, texto TEXT, fecha TEXT);
            """)
            con.commit()
        finally:
            con.close()

    def connect(self):
        con = sqlite3.connect(self.path, timeout=5)
        con.row_factory = sqlite3.Row
        return con

    def installed(self):
        try:
            for line in Path(self.ini).read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("WorkshopItems="):
                    return set(line.partition("=")[2].split(";"))
        except OSError:
            pass
        return set()

    def list(self, identity):
        installed = self.installed()
        with contextlib.closing(self.connect()) as con, con:
            rows = con.execute("""SELECT m.*,
              SUM(CASE WHEN v.voto=1 THEN 1 ELSE 0 END) a_favor, SUM(CASE WHEN v.voto=-1 THEN 1 ELSE 0 END) en_contra,
              MAX(CASE WHEN v.identidad=? THEN v.voto ELSE 0 END) mi_voto,
              (SELECT COUNT(*) FROM comentarios c WHERE c.mod_id=m.id) n_comentarios
              FROM mods m LEFT JOIN votos v ON v.mod_id=m.id GROUP BY m.id ORDER BY m.id DESC LIMIT 200""", (identity,)).fetchall()
            result=[]
            for row in rows:
                d=dict(row); d["tags"]=json.loads(d["tags"] or "[]"); d["ya_instalado"]=d["workshop_id"] in installed
                d["comentarios"]=[dict(x) for x in con.execute("SELECT id,autor,texto,fecha FROM comentarios WHERE mod_id=? ORDER BY id DESC LIMIT 20",(d["id"],))]
                d.pop("workshop_id",None); d.pop("identidad",None); result.append(d)
            return result

    def vote(self, mod_id, identity, vote):
        with contextlib.closing(self.connect()) as con, con:
            if vote == 0: con.execute("DELETE FROM votos WHERE mod_id=? AND identidad=?",(mod_id,identity))
            else: con.execute("INSERT INTO votos VALUES(?,?,?) ON CONFLICT(mod_id,identidad) DO UPDATE SET voto=excluded.voto",(mod_id,identity,vote))

    def comment(self, mod_id, identity, author, text):
        day=datetime.date.today().isoformat()
        with contextlib.closing(self.connect()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            if con.execute("SELECT COUNT(*) FROM comentarios WHERE identidad=? AND fecha LIKE ?",(identity,day+"%",)).fetchone()[0] >= 20: raise ValueError("comment_limit")
            con.execute("INSERT INTO comentarios(mod_id,identidad,autor,texto,fecha) VALUES(?,?,?,?,?)",(mod_id,identity,author,text,datetime.datetime.now().isoformat()))

    def state(self, mod_id, state, reason):
        with contextlib.closing(self.connect()) as con, con: con.execute("UPDATE mods SET estado=?,motivo=? WHERE id=?",(state,reason,mod_id))

    def delete(self, mod_id=None, comment_id=None):
        with contextlib.closing(self.connect()) as con, con:
            if comment_id is not None: con.execute("DELETE FROM comentarios WHERE id=?",(comment_id,))
            else: con.execute("DELETE FROM comentarios WHERE mod_id=?",(mod_id,)); con.execute("DELETE FROM votos WHERE mod_id=?",(mod_id,)); con.execute("DELETE FROM mods WHERE id=?",(mod_id,))

    def propose(self, raw, identity, author):
        if not isinstance(raw,str) or not WORKSHOP_RE.fullmatch(raw): raise ValueError("invalid_url")
        wid = raw if raw.isdigit() else urllib.parse.parse_qs(urllib.parse.urlsplit(raw).query).get("id",[""])[0]
        with contextlib.closing(self.connect()) as con, con:
            old=con.execute("SELECT id FROM mods WHERE workshop_id=?",(wid,)).fetchone()
            if old: return old[0]
            day=datetime.date.today().isoformat()
            if con.execute("SELECT COUNT(*) FROM mods WHERE identidad=? AND fecha LIKE ?",(identity,day+"%",)).fetchone()[0]>=3: raise ValueError("proposal_limit")
        data=urllib.parse.urlencode({"itemcount":"1","publishedfileids[0]":wid}).encode()
        req=urllib.request.Request("https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/",data=data,method="POST")
        with urllib.request.urlopen(req,timeout=5) as response: value=json.loads(response.read(262145))
        item=value["response"]["publishedfiledetails"][0]
        if int(item.get("consumer_app_id", 0)) != 108600 or int(item.get("file_type", -1)) == 2 or int(item.get("result", 1)) != 1: raise ValueError("invalid_workshop_item")
        tags=[x.get("tag","") for x in item.get("tags",[]) if x.get("tag")]
        build=next((x for x in tags if x.casefold().startswith("build ")), "")
        with contextlib.closing(self.connect()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            old=con.execute("SELECT id FROM mods WHERE workshop_id=?",(wid,)).fetchone()
            if old: return old[0]
            if con.execute("SELECT COUNT(*) FROM mods WHERE identidad=? AND fecha LIKE ?",(identity,datetime.date.today().isoformat()+"%",)).fetchone()[0]>=3: raise ValueError("proposal_limit")
            cur=con.execute("INSERT INTO mods(workshop_id,titulo,url,preview_url,subs,tags,build,autor,identidad,fecha) VALUES(?,?,?,?,?,?,?,?,?,?)",
             (wid,item.get("title",wid),"https://steamcommunity.com/sharedfiles/filedetails/?id="+wid,item.get("preview_url",""),int(item.get("subscriptions",0)),json.dumps(tags),build,author,identity,datetime.datetime.now().isoformat()))
            return cur.lastrowid


class RateLimiter:
    """Solo limita a quien aun no ha demostrado su contrasena. Con la clave correcta no hay limite."""

    def __init__(self, user_fail_limit=5, global_limit=1200, now=time.monotonic, ip_fail_limit=20):
        self.user_fail_limit = user_fail_limit
        self.ip_fail_limit = ip_fail_limit
        self.global_limit = global_limit
        self.now = now
        self.ip_fail: dict[str, collections.deque[float]] = {}
        self.user: dict[str, collections.deque[float]] = {}
        self.trusted: dict[bytes, float] = {}
        self.global_requests: collections.deque[float] = collections.deque()
        self.lock = threading.Lock()

    @staticmethod
    def _trim(queue: collections.deque[float], cutoff: float) -> None:
        while queue and queue[0] <= cutoff:
            queue.popleft()

    @staticmethod
    def _key(username: str, pwd_hash: str) -> bytes:
        return hashlib.sha256(f"{username.casefold()}\0{pwd_hash}".encode("utf-8")).digest()

    def retry(self, ip: str, username: str, pwd_hash: str) -> int | None:
        current = self.now()
        with self.lock:
            if self.trusted.get(self._key(username, pwd_hash), 0) > current:
                return None
            self._trim(self.global_requests, current - 60)
            waits = []
            for queue, limit in ((self.ip_fail.get(ip), self.ip_fail_limit),
                                 (self.user.get(username.casefold()), self.user_fail_limit)):
                if queue is None:
                    continue
                self._trim(queue, current - 900)
                if len(queue) >= limit:
                    waits.append(queue[0] + 900 - current)
            if len(self.global_requests) >= self.global_limit:
                waits.append(self.global_requests[0] + 60 - current)
            if waits:
                return max(1, int(max(waits) + 0.999))
            self.global_requests.append(current)
        return None

    def succeeded(self, username: str, pwd_hash: str) -> None:
        with self.lock:
            self.trusted[self._key(username, pwd_hash)] = self.now() + 86400

    def failed(self, username: str, pwd_hash: str, ip: str) -> None:
        current = self.now()
        with self.lock:
            self.trusted.pop(self._key(username, pwd_hash), None)
            self.user.setdefault(username.casefold(), collections.deque()).append(current)
            self.ip_fail.setdefault(ip, collections.deque()).append(current)


LINE_RE = re.compile(
    r'^\[(?P<stamp>\d{2}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3})\].*?'
    r'message="(?P<message>[^"]+)".*?username="(?P<username>[^"]+)"')
CLOSE_MESSAGES = {"receive-disconnect", "disconnection-notification", "connection-lost"}


DEATH_RE = re.compile(r'^\[(?P<stamp>\d{2}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3})\]\s+user\s+(?P<username>.{1,48}?)\s+died at\s+\(')


def season_stats(log_root, season_start):
    since = datetime.datetime.strptime(season_start, "%Y-%m-%d %H:%M")
    root = Path(log_root)
    events, deaths, names = [], set(), {}
    for pattern, regex in (("*connections.txt", LINE_RE), ("*_user.txt", DEATH_RE)):
        for path in list(root.glob(pattern)) + list(root.glob("logs_*/" + pattern)):
            try:
                with path.open(encoding="utf-8", errors="replace") as source:
                    for line in source:
                        match = regex.search(line)
                        if not match:
                            continue
                        stamp = datetime.datetime.strptime(match.group("stamp"), "%d-%m-%y %H:%M:%S.%f")
                        if stamp < since:
                            continue
                        name = match.group("username")
                        names.setdefault(name.casefold(), name)
                        if regex is DEATH_RE:
                            deaths.add((stamp, name.casefold()))
                        elif match.group("message") == "player-connect" or match.group("message") in CLOSE_MESSAGES:
                            events.append((stamp, name.casefold(), match.group("message")))
            except OSError:
                continue
    result = {key: {"seconds": 0.0, "deaths": 0} for key in names}
    opened = {}
    for stamp, name, message in sorted(events):
        if message == "player-connect":
            opened[name] = stamp
        elif name in opened:
            result[name]["seconds"] += max(0.0, (stamp - opened.pop(name)).total_seconds())
    for _, name in deaths:
        result[name]["deaths"] += 1
    return {names[key]: value for key, value in result.items()}


PERK_RE = re.compile(r'^\[(?P<stamp>\d{2}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3})\] \[\d+\]\[(?P<username>[^\]]{1,48})\]\[[^\]]*\]\[(?P<rest>.*)\]\[Hours Survived: (?P<hours>\d+)\]')


def perk_stats(log_root, season_start):
    since = datetime.datetime.strptime(season_start, "%Y-%m-%d %H:%M")
    root = Path(log_root)
    found = []
    for path in list(root.glob("*PerkLog.txt")) + list(root.glob("logs_*/*PerkLog.txt")):
        try:
            with path.open(encoding="utf-8", errors="replace") as source:
                for line in source:
                    match = PERK_RE.match(line.rstrip())
                    if not match:
                        continue
                    stamp = datetime.datetime.strptime(match.group("stamp"), "%d-%m-%y %H:%M:%S.%f")
                    if stamp >= since:
                        found.append((stamp, match.group("username"), match.group("rest"), int(match.group("hours"))))
        except OSError:
            continue
    result = {}
    for _, name, rest, hours in sorted(found, key=lambda item: item[0]):
        entry = result.setdefault(name.casefold(), {"name": name, "perks": {}, "hours": 0})
        entry["hours"] = hours
        if rest.startswith("Level Changed]["):
            parts = rest.split("][")
            if len(parts) >= 3 and parts[2].isdigit():
                entry["perks"][parts[1]] = int(parts[2])
        elif "=" in rest:
            levels = {}
            for chunk in rest.split(","):
                key, _, value = chunk.strip().partition("=")
                if key and value.isdigit():
                    levels[key] = int(value)
            if levels:
                entry["perks"] = levels
    return result


def online_now(log_root):
    opened = {}
    events = []
    for path in Path(log_root).glob("*connections.txt"):
        try:
            with path.open(encoding="utf-8", errors="replace") as source:
                for line in source:
                    match = LINE_RE.search(line)
                    if match and (match.group("message") == "player-connect" or match.group("message") in CLOSE_MESSAGES):
                        stamp = datetime.datetime.strptime(match.group("stamp"), "%d-%m-%y %H:%M:%S.%f")
                        events.append((stamp, match.group("username"), match.group("message")))
        except OSError:
            continue
    for _, name, message in sorted(events, key=lambda item: item[0]):
        if message == "player-connect":
            opened[name.casefold()] = name
        else:
            opened.pop(name.casefold(), None)
    return sorted(opened.values(), key=str.casefold)


NEWS_URL_RE = re.compile(r"^https://(www\.)?(youtube\.com|youtu\.be|tiktok\.com|instagram\.com|discord\.gg)/[A-Za-z0-9_./?=&%@-]{1,200}$")
_news_cache = {"at": 0.0, "items": []}


def parse_youtube(xml_bytes):
    ns = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
    items = []
    for entry in ElementTree.fromstring(xml_bytes).findall("a:entry", ns)[:6]:
        video = entry.findtext("yt:videoId", "", ns)
        if not re.fullmatch(r"[A-Za-z0-9_-]{6,20}", video):
            continue
        items.append({"red": "youtube", "titulo": CONTROL_RE.sub("", entry.findtext("a:title", "", ns))[:120],
                      "url": "https://www.youtube.com/watch?v=" + video, "fecha": entry.findtext("a:published", "", ns)[:10],
                      "imagen": f"https://i.ytimg.com/vi/{video}/mqdefault.jpg"})
    return items


def manual_news(path):
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and NEWS_URL_RE.match(str(item.get("url", ""))):
            items.append({"red": "aviso", "titulo": CONTROL_RE.sub("", str(item.get("titulo", "")))[:120], "url": item["url"],
                          "fecha": str(item.get("fecha", ""))[:10], "imagen": ""})
    return items[:4]


def news(config):
    if time.monotonic() - _news_cache["at"] >= 1800 or not _news_cache["at"]:
        if re.fullmatch(r"UC[A-Za-z0-9_-]{22}", config.youtube_channel):
            try:
                url = "https://www.youtube.com/feeds/videos.xml?channel_id=" + config.youtube_channel
                with urllib.request.urlopen(url, timeout=6) as response:
                    _news_cache["items"] = parse_youtube(response.read(500000))
            except (OSError, ValueError, ElementTree.ParseError):
                pass
        _news_cache["at"] = time.monotonic()
    return (manual_news(config.news_file) + _news_cache["items"])[:8]


def calculate_hours(log_root: str | os.PathLike[str]) -> dict[str, float]:
    events: list[tuple[datetime.datetime, str, str]] = []
    root = Path(log_root)
    paths = list(root.glob("*connections.txt")) + list(root.glob("logs_*/*connections.txt"))
    for path in paths:
        try:
            with path.open(encoding="utf-8", errors="replace") as source:
                for line in source:
                    match = LINE_RE.search(line)
                    if match and match.group("message") in ({"player-connect"} | CLOSE_MESSAGES):
                        stamp = datetime.datetime.strptime(match.group("stamp"), "%d-%m-%y %H:%M:%S.%f")
                        events.append((stamp, match.group("username").casefold(), match.group("message")))
        except OSError:
            continue
    opened: dict[str, datetime.datetime] = {}
    seconds: collections.defaultdict[str, float] = collections.defaultdict(float)
    for stamp, username, message in sorted(events):
        if message == "player-connect":
            opened[username] = stamp
        elif username in opened and stamp >= opened[username]:
            seconds[username] += (stamp - opened.pop(username)).total_seconds()
    return {username: round(total / 3600, 3) for username, total in seconds.items()}


class HoursCache:
    def __init__(self, logs: str, interval: int):
        self.logs = logs
        self.interval = interval
        self.values: dict[str, float] = {}
        self.lock = threading.Lock()
        self.stop_event = threading.Event()

    def refresh(self) -> None:
        values = calculate_hours(self.logs)
        with self.lock:
            self.values = values

    def get(self, username: str) -> float:
        with self.lock:
            return self.values.get(username.casefold(), 0.0)

    def run(self) -> None:
        while not self.stop_event.is_set():
            self.refresh()
            self.stop_event.wait(self.interval)


def client_ip(socket_ip: str, forwarded: str | None) -> str:
    if socket_ip != "127.0.0.1" or not forwarded:
        return socket_ip
    candidate = forwarded.strip()
    try:
        ipaddress.ip_address(candidate)
        return candidate
    except ValueError:
        return socket_ip


class App:
    def __init__(self, config: Config, log_stream=None, start_cache=True):
        self.config = config
        self.log_stream = log_stream or sys.stdout
        self.rate = RateLimiter()
        self.hours = HoursCache(config.logs, config.cache_seconds)
        self.mods = ModsStore(config.mods_database, config.ini)
        self.community = CommunityStore(config.community_database, config.pzrank, config.ranking_excluded, min(config.cache_seconds, 300), config.swp_export,
                                        config.logs, config.season_start)
        self.cache_thread = None
        if start_cache:
            self.cache_thread = threading.Thread(target=self.hours.run, daemon=True)
            self.cache_thread.start()
        else:
            self.hours.refresh()

    def log(self, result: str, username: str = "-") -> None:
        safe_user = username.replace("\r", "").replace("\n", "")[:32]
        print(f"{datetime.datetime.now().astimezone().isoformat(timespec='seconds')} {result} {safe_user}",
              file=self.log_stream, flush=True)

    def check(self, username: str, pwd_hash: str) -> dict:
        """Autentica abriendo siempre la base de datos del juego con mode=ro."""
        uri = Path(self.config.database).resolve().as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=self.config.socket_timeout)
        try:
            row = con.execute(
                "SELECT password, steamid FROM whitelist WHERE LOWER(username)=LOWER(?) AND world=? LIMIT 1",
                (username, self.config.world)).fetchone()
        finally:
            con.close()
        if row is None:
            return {"result": "no_user"}
        if not hmac.compare_digest(str(row[0]), pwd_hash):
            return {"result": "bad_password"}
        return {"result": "ok", "hours": self.hours.get(username),
                "identity": str(row[1]) if row[1] else username.casefold()}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(self.app.config.socket_timeout)
        return sock, address


class Handler(BaseHTTPRequestHandler):
    server_version = "SWAuth"
    sys_version = ""

    @property
    def app(self) -> App:
        return self.server.app

    def log_message(self, _format, *args):
        return

    def _json(self, status: int, value: dict) -> None:
        data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if urlsplit(self.path).path == "/v1/salud":
            self._json(200, {"ok": True})
        else:
            self._json(404, {"error": "not_found"})

    def do_POST(self):
        path = urlsplit(self.path).path
        allowed = {"/v1/cuenta", "/v1/mods/lista", "/v1/mods/proponer", "/v1/mods/votar", "/v1/mods/comentar", "/v1/mods/estado", "/v1/mods/borrar",
                   "/v1/clasificacion", "/v1/ficha", "/v1/ficha/visibilidad", "/v1/normas", "/v1/conectados", "/v1/novedades"}
        if self.app.config.gallery:
            allowed.update({"/v1/galeria/lista", "/v1/galeria/anadir", "/v1/galeria/borrar"})
        if path not in allowed:
            self._json(404, {"error": "not_found"})
            return
        if self.headers.get_content_type() != "application/json":
            self._json(415, {"error": "content_type"})
            return
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            length = -1
        if length < 0:
            self._json(411, {"error": "length_required"})
            return
        if length > self.app.config.max_body:
            self._json(413, {"error": "body_too_large"})
            return
        def strict_object(pairs):
            value = {}
            for key, item in pairs:
                if key in value:
                    raise ValueError("duplicate key")
                value[key] = item
            return value

        try:
            value = json.loads(
                self.rfile.read(length).decode("utf-8"), object_pairs_hook=strict_object,
                parse_constant=lambda _value: (_ for _ in ()).throw(ValueError("invalid constant")))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            self._json(400, {"error": "invalid_json"})
            return
        if (not isinstance(value, dict) or not {"username", "hash"}.issubset(value) or
                not isinstance(value["username"], str) or not isinstance(value["hash"], str) or
                not 1 <= len(value["username"]) <= 32 or not 1 <= len(value["hash"]) <= 128):
            self._json(400, {"error": "invalid_request"})
            return
        username = value["username"]
        if path == "/v1/cuenta" and set(value) != {"username", "hash"}:
            self._json(400, {"error": "invalid_request"})
            return
        ip = client_ip(self.client_address[0], self.headers.get("CF-Connecting-IP"))
        retry = self.app.rate.retry(ip, username, value["hash"])
        if retry is not None:
            self.app.log("rate_user", username)
            self._json(429, {"error": "rate_limited", "retry_after": retry})
            return
        try:
            result = self.app.check(username, value["hash"])
        except sqlite3.Error:
            self.app.log("server_error", username)
            self._json(503, {"error": "unavailable"})
            return
        if result["result"] == "ok":
            self.app.rate.succeeded(username, value["hash"])
        else:
            self.app.rate.failed(username, value["hash"], ip)
        self.app.log(result["result"], username)
        if result["result"] != "ok" or path == "/v1/cuenta":
            result.pop("identity", None)
            self._json(200, result); return
        hours=result["hours"]; staff=username.casefold() in {x.casefold() for x in self.app.config.staff}
        can=staff or hours >= self.app.config.min_hours; identity=result["identity"]
        try:
            if path == "/v1/clasificacion":
                self._json(200, self.app.community.ranking(username)); return
            if path == "/v1/ficha":
                target = value.get("jugador") or username
                if not isinstance(target, str) or not 1 <= len(target) <= 48: raise ValueError("invalid_player")
                own = target.casefold() == username.casefold()
                profile = self.app.community.profile_for(target, own)
                if profile is None: self._json(404, {"error": "player_not_found"}); return
                self._json(200, {"ficha": profile, "propia": own, "visible": self.app.community.visible(username.casefold()),
                                 "ropa_visible": self.app.community.clothes_visible(username.casefold())}); return
            if path == "/v1/ficha/visibilidad":
                if "ropa" in value:
                    if "mostrar" in value or not isinstance(value["ropa"], bool): raise ValueError("invalid_visibility")
                    self.app.community.set_clothes_visible(username.casefold(), value["ropa"])
                    self._json(200, {"ok": True, "ropa": value["ropa"]}); return
                if not isinstance(value.get("mostrar"), bool): raise ValueError("invalid_visibility")
                self.app.community.set_visible(username.casefold(), value["mostrar"])
                self._json(200, {"ok": True, "mostrar": value["mostrar"]}); return
            if path == "/v1/conectados":
                self._json(200, {"jugadores": online_now(self.app.config.logs)[:128]}); return
            if path == "/v1/novedades":
                self._json(200, {"items": news(self.app.config)}); return
            if path == "/v1/normas":
                try: text = Path(self.app.config.norms).read_text(encoding="utf-8")[:100000]
                except OSError: text = "Aun no publicadas"
                self._json(200, {"texto": text}); return
            if path.startswith("/v1/galeria/"):
                if not staff: self._json(403, {"error": "staff_only"}); return
                if path == "/v1/galeria/lista": self._json(200, {"items": self.app.community.gallery_list()}); return
                if path == "/v1/galeria/anadir":
                    title, url = str(value.get("titulo", ""))[:100], str(value.get("url", ""))[:500]
                    if not title or not re.fullmatch(r"https://[^\s]+", url): raise ValueError("invalid_gallery_item")
                    item_id = self.app.community.gallery_add(title, url)
                else:
                    item_id = int(value.get("id", 0)); self.app.community.gallery_delete(item_id)
                self._json(200, {"ok": True, "id": item_id}); return
            if path == "/v1/mods/lista":
                self._json(200,{"yo":{"horas":hours,"min_horas":self.app.config.min_hours,"puede":can,"staff":staff},"mods":self.app.mods.list(identity)}); return
            if not can and path in {"/v1/mods/proponer","/v1/mods/votar","/v1/mods/comentar"}:
                self._json(403,{"error":"insufficient_hours"}); return
            if path in {"/v1/mods/estado","/v1/mods/borrar"} and not staff:
                self._json(403,{"error":"staff_only"}); return
            if path == "/v1/mods/proponer": mod_id=self.app.mods.propose(value.get("url"),identity,username)
            elif path == "/v1/mods/votar":
                if value.get("voto") not in (-1,0,1): raise ValueError("invalid_vote")
                self.app.mods.vote(int(value.get("id",0)),identity,value["voto"]); mod_id=value["id"]
            elif path == "/v1/mods/comentar":
                text=CONTROL_RE.sub("",value.get("texto","")).strip()
                if not 1 <= len(text) <= 300: raise ValueError("invalid_comment")
                self.app.mods.comment(int(value.get("id",0)),identity,username,text); mod_id=value["id"]
            elif path == "/v1/mods/estado":
                if value.get("estado") not in {"pendiente","estudio","aceptado","rechazado"}: raise ValueError("invalid_state")
                reason=CONTROL_RE.sub("",str(value.get("motivo","")))[:300]; self.app.mods.state(int(value.get("id",0)),value["estado"],reason); mod_id=value["id"]
            else:
                has_id="id" in value; has_comment="comentario_id" in value
                if has_id == has_comment: raise ValueError("invalid_delete")
                self.app.mods.delete(value.get("id"),value.get("comentario_id")); mod_id=value.get("id")
            self._json(200,{"ok":True,"id":mod_id}); return
        except (ValueError, KeyError, TypeError) as error:
            self._json(400,{"error":str(error)}); return
        except (sqlite3.Error, OSError, urllib.error.URLError, json.JSONDecodeError):
            self._json(503,{"error":"unavailable"}); return


def run_death_wall(log_root, state_path, pattern, send):
    regex = re.compile(pattern, re.IGNORECASE)
    files = sorted(Path(log_root).glob("**/*_user.txt"), key=lambda item: item.name)
    state_file = Path(state_path)
    if not state_file.exists():
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps({p.name: p.stat().st_size for p in files}), encoding="utf-8")
        return 0
    try: offsets = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError): offsets = {}
    deaths = []
    for path in files:
        start = min(int(offsets.get(path.name, 0)), path.stat().st_size)
        with path.open(encoding="utf-8", errors="replace") as source:
            source.seek(start)
            for line in source:
                match = regex.search(line)
                if match:
                    player = CONTROL_RE.sub("", match.group("player")).strip()[:48]
                    if player: deaths.append(player)
            offsets[path.name] = source.tell()
    for player in deaths[:10]: send({"content": f"💀 {player} ha muerto.", "allowed_mentions": {"parse": []}})
    state_file.write_text(json.dumps(offsets, ensure_ascii=False), encoding="utf-8")
    return min(len(deaths), 10)


def make_server(config: Config, app: App | None = None) -> Server:
    if config.host != "127.0.0.1":
        raise ValueError("swauth solo puede escuchar en 127.0.0.1")
    server = Server((config.host, config.port), Handler)
    server.app = app or App(config)
    return server


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=os.path.expanduser("~/swauth/swauth.conf"))
    args = parser.parse_args()
    config = load_config(args.config)
    server = make_server(config)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
