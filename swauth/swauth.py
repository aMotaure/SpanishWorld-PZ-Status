from __future__ import annotations

import argparse
import collections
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
    METRICS = (("zombis", ("zombies",), 1.0), ("horas_sobrevividas", ("survivalHours",), 1.0),
               ("muertes", ("deaths",), 1.0), ("distancia_km", ("distance", "totalKm"), 1.0),
               ("tiempo_jugado_horas", ("playMinutes",), 1 / 60))

    SWP_FIELDS = {"titulo", "genero", "icono", "descripcion", "faccion", "tiempo", "vivo", "vivoMax",
                  "muertes", "zombis", "mutantes", "bandidos", "km", "perks", "mayorPez", "ultimaConexion"}

    def __init__(self, database, pzrank, excluded, cache_seconds=300, swp_export=""):
        self.database, self.pzrank, self.swp_export = database, pzrank, swp_export
        self.excluded = {x.casefold() for x in excluded}
        self.cache_seconds, self.cached_at, self.cached_players = cache_seconds, 0.0, []
        Path(database).parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(database)) as con, con:
            con.executescript("""
            CREATE TABLE IF NOT EXISTS profile_visibility(identity TEXT PRIMARY KEY, visible INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS gallery(id INTEGER PRIMARY KEY, title TEXT NOT NULL, url TEXT NOT NULL, created_at TEXT NOT NULL);
            """)

    def players(self):
        if time.monotonic() - self.cached_at < self.cache_seconds:
            return self.cached_players
        players = self._swp_players()
        if players is None:
            try:
                raw = json.loads(Path(self.pzrank).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return []
            players = [p for p in raw.get("players", []) if isinstance(p, dict) and isinstance(p.get("name"), str)]
        self.cached_players = players
        self.cached_at = time.monotonic()
        return self.cached_players

    def _swp_players(self):
        if not self.swp_export:
            return None
        try:
            raw = json.loads(Path(self.swp_export).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict) or raw.get("schema") != 1 or not isinstance(raw.get("players"), list):
            return None
        result = []
        for player in raw["players"]:
            if (not isinstance(player, dict) or not isinstance(player.get("usuario"), str) or
                    not player["usuario"] or not self.SWP_FIELDS.issubset(player)):
                return None
            result.append(player)
        return result

    @staticmethod
    def _name(player):
        return player.get("usuario", player.get("name", ""))

    @staticmethod
    def _swp_metric(player, key):
        if "usuario" not in player:
            return None
        mapping = {"zombis": "zombis", "horas_sobrevividas": "vivo", "muertes": "muertes",
                   "distancia_km": "km", "tiempo_jugado_horas": "tiempo"}
        value = player.get(mapping[key], 0)
        if key == "tiempo_jugado_horas":
            value = float(value) / 3600
        return float(value) if isinstance(value, (int, float)) else 0.0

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

    def profile(self, name):
        player = next((p for p in self.players() if self._name(p).casefold() == name.casefold()), None)
        if not player:
            return None
        result = {"jugador": re.sub(r"[\x00-\x1f<>]", "", self._name(player))[:48]}
        if "usuario" in player:
            fish = player.get("mayorPez") or {}
            result.update({
                "titulo": str(player.get("titulo", ""))[:80], "genero": str(player.get("genero", ""))[:20],
                "icono": str(player.get("icono", ""))[:80], "descripcion": str(player.get("descripcion", ""))[:300],
                "faccion": str(player.get("faccion", ""))[:80], "horas_sobrevividas": round(float(player.get("vivo", 0)), 2),
                "max_horas_sobrevividas": round(float(player.get("vivoMax", 0)), 2), "muertes": int(player.get("muertes", 0)),
                "zombis": int(player.get("zombis", 0)), "mutantes": int(player.get("mutantes", 0)),
                "bandidos": int(player.get("bandidos", 0)), "distancia_km": round(float(player.get("km", 0)), 2),
                "tiempo_jugado_horas": round(float(player.get("tiempo", 0)) / 3600, 2),
                "perks": player.get("perks", {}), "mayor_pez": {"cm": int(fish.get("cm", 0)), "nombre": str(fish.get("nombre", ""))[:80]},
                "ultima_conexion": int(player.get("ultimaConexion", 0)),
                "profesion": str(player.get("profesion", ""))[:60],
                "rasgos": [str(x)[:60] for x in player.get("rasgos") or [] if isinstance(x, str)][:40],
                "ropa": [str(x.get("n", ""))[:80] for x in player.get("ropa") or [] if isinstance(x, dict)][:30],
                "arma_favorita": self._weapon(player.get("armaFav")),
                "puestos": self._positions(self._name(player)),
            })
            return result
        for key, path, factor in self.METRICS:
            result[key] = round(_metric(player, *path) * factor, 2)
        return result

    def ranking(self, own_name):
        categories = {}
        players = [p for p in self.players() if self._name(p).casefold() not in self.excluded]
        for key, path, factor in self.METRICS:
            rows = sorted(((self._name(p), round(self._swp_metric(p, key) if self._swp_metric(p, key) is not None else _metric(p, *path) * factor, 2)) for p in players), key=lambda x: (-x[1], x[0].casefold()))
            ranked = [{"posicion": i + 1, "jugador": n, "valor": v} for i, (n, v) in enumerate(rows)]
            own = next((row for row in ranked if row["jugador"].casefold() == own_name.casefold()), None)
            categories[key] = {"top": ranked[:25], "yo": own, "total": len(ranked)}
        return {"categorias": categories}

    def visible(self, identity):
        with contextlib.closing(sqlite3.connect(self.database)) as con:
            row = con.execute("SELECT visible FROM profile_visibility WHERE identity=?", (identity,)).fetchone()
        return bool(row and row[0])

    def set_visible(self, identity, visible):
        with contextlib.closing(sqlite3.connect(self.database)) as con, con:
            con.execute("INSERT INTO profile_visibility VALUES(?,?) ON CONFLICT(identity) DO UPDATE SET visible=excluded.visible", (identity, int(visible)))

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
    def __init__(self, ip_limit=20, user_fail_limit=5, global_limit=300, now=time.monotonic):
        self.ip_limit = ip_limit
        self.user_fail_limit = user_fail_limit
        self.global_limit = global_limit
        self.now = now
        self.ip: dict[str, collections.deque[float]] = {}
        self.user: dict[str, collections.deque[float]] = {}
        self.global_requests: collections.deque[float] = collections.deque()
        self.lock = threading.Lock()

    @staticmethod
    def _trim(queue: collections.deque[float], cutoff: float) -> None:
        while queue and queue[0] <= cutoff:
            queue.popleft()

    def allow(self, ip: str) -> int | None:
        current = self.now()
        with self.lock:
            ip_queue = self.ip.setdefault(ip, collections.deque())
            self._trim(ip_queue, current - 900)
            self._trim(self.global_requests, current - 60)
            waits = []
            if len(ip_queue) >= self.ip_limit:
                waits.append(ip_queue[0] + 900 - current)
            if len(self.global_requests) >= self.global_limit:
                waits.append(self.global_requests[0] + 60 - current)
            if waits:
                return max(1, int(max(waits) + 0.999))
            ip_queue.append(current)
            self.global_requests.append(current)
        return None

    def user_retry(self, username: str) -> int | None:
        current = self.now()
        key = username.casefold()
        with self.lock:
            queue = self.user.setdefault(key, collections.deque())
            self._trim(queue, current - 900)
            if len(queue) >= self.user_fail_limit:
                return max(1, int(queue[0] + 900 - current + 0.999))
        return None

    def failed(self, username: str) -> None:
        current = self.now()
        key = username.casefold()
        with self.lock:
            queue = self.user.setdefault(key, collections.deque())
            self._trim(queue, current - 900)
            queue.append(current)


LINE_RE = re.compile(
    r'^\[(?P<stamp>\d{2}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3})\].*?'
    r'message="(?P<message>[^"]+)".*?username="(?P<username>[^"]+)"')
CLOSE_MESSAGES = {"receive-disconnect", "disconnection-notification", "connection-lost"}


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
        self.community = CommunityStore(config.community_database, config.pzrank, config.ranking_excluded, min(config.cache_seconds, 300), config.swp_export)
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

    def _limited(self) -> bool:
        ip = client_ip(self.client_address[0], self.headers.get("CF-Connecting-IP"))
        retry = self.app.rate.allow(ip)
        if retry is not None:
            self.app.log("rate_ip")
            self._json(429, {"error": "rate_limited", "retry_after": retry})
            return True
        return False

    def do_GET(self):
        if self._limited():
            return
        if urlsplit(self.path).path == "/v1/salud":
            self._json(200, {"ok": True})
        else:
            self._json(404, {"error": "not_found"})

    def do_POST(self):
        if self._limited():
            return
        path = urlsplit(self.path).path
        allowed = {"/v1/cuenta", "/v1/mods/lista", "/v1/mods/proponer", "/v1/mods/votar", "/v1/mods/comentar", "/v1/mods/estado", "/v1/mods/borrar",
                   "/v1/clasificacion", "/v1/ficha", "/v1/ficha/visibilidad", "/v1/normas"}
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
        retry = self.app.rate.user_retry(username)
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
        if result["result"] != "ok":
            self.app.rate.failed(username)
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
                if not own and not self.app.community.visible(target.casefold()):
                    self._json(403, {"error": "profile_hidden"}); return
                profile = self.app.community.profile(target)
                if profile is None: self._json(404, {"error": "player_not_found"}); return
                self._json(200, {"ficha": profile, "propia": own, "visible": self.app.community.visible(username.casefold())}); return
            if path == "/v1/ficha/visibilidad":
                if not isinstance(value.get("mostrar"), bool): raise ValueError("invalid_visibility")
                self.app.community.set_visible(username.casefold(), value["mostrar"])
                self._json(200, {"ok": True, "mostrar": value["mostrar"]}); return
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
