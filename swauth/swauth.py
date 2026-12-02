from __future__ import annotations

import argparse
import collections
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
    )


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
        uri = Path(self.config.database).resolve().as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=self.config.socket_timeout)
        try:
            row = con.execute(
                "SELECT password FROM whitelist WHERE LOWER(username)=LOWER(?) AND world=? LIMIT 1",
                (username, self.config.world)).fetchone()
        finally:
            con.close()
        if row is None:
            return {"result": "no_user"}
        if not hmac.compare_digest(str(row[0]), pwd_hash):
            return {"result": "bad_password"}
        return {"result": "ok", "hours": self.hours.get(username)}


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
        if urlsplit(self.path).path != "/v1/cuenta":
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
        if (not isinstance(value, dict) or set(value) != {"username", "hash"} or
                not isinstance(value["username"], str) or not isinstance(value["hash"], str) or
                not 1 <= len(value["username"]) <= 32 or not 1 <= len(value["hash"]) <= 128):
            self._json(400, {"error": "invalid_request"})
            return
        username = value["username"]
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
        self._json(200, result)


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
