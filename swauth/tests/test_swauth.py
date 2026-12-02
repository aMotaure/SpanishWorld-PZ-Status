import io
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import swauth


class SWAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db = root / "SpanishWorld.db"
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE whitelist(username TEXT, password TEXT, world TEXT, lastConnection TEXT, steamid TEXT)")
        con.execute("INSERT INTO whitelist VALUES(?, ?, ?, ?, ?)", ("Motta", "hash-correcto", "SpanishWorld", "", ""))
        con.commit()
        con.close()
        self.logs = root / "Logs"
        self.logs.mkdir()
        self.log_output = io.StringIO()
        cfg = swauth.Config(str(self.db), str(self.logs), "SpanishWorld", "127.0.0.1", 0, 2048, 2.0, 600)
        self.app = swauth.App(cfg, log_stream=self.log_output, start_cache=False)
        self.server = swauth.make_server(cfg, self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        self.tmp.cleanup()

    def request(self, path, body=None, headers=None):
        data = None if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data=data, method="POST" if body is not None else "GET",
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=3) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_salud_y_cuenta(self):
        status, data = self.request("/v1/salud")
        self.assertEqual((status, data), (200, {"ok": True}))
        status, data = self.request("/v1/cuenta", {"username": "mOtTa", "hash": "hash-correcto"})
        self.assertEqual(status, 200)
        self.assertEqual(data, {"result": "ok", "hours": 0.0})

    def test_resultados_de_cuenta(self):
        self.assertEqual(self.request("/v1/cuenta", {"username": "Motta", "hash": "otro"})[1],
                         {"result": "bad_password"})
        self.assertEqual(self.request("/v1/cuenta", {"username": "Nadie", "hash": "otro"})[1],
                         {"result": "no_user"})

    def test_logs_de_conexiones_suman_sesiones_cerradas(self):
        (self.logs / "connections.txt").write_text(
            '[01-12-26 10:00:00.000] message="player-connect" username="Motta"\n'
            '[01-12-26 11:30:00.000] message="receive-disconnect" username="Motta"\n'
            '[01-12-26 12:00:00.000] message="player-connect" username="Otro"\n', encoding="utf-8")
        old = self.logs / "logs_2026-11-30"
        old.mkdir()
        (old / "connections.txt").write_text(
            '[30-11-26 20:00:00.000] message="player-connect" username="MOTTA"\n'
            '[30-11-26 20:30:00.000] message="connection-lost" username="MOTTA"\n', encoding="utf-8")
        self.assertEqual(swauth.calculate_hours(self.logs)["motta"], 2.0)

    def test_json_invalido_y_cuerpo_enorme(self):
        self.assertEqual(self.request("/v1/cuenta", b"{")[0], 400)
        self.assertEqual(self.request("/v1/cuenta", b"x" * 2049)[0], 413)
        self.assertEqual(self.request("/v1/cuenta", {"username": "Motta", "hash": "x", "extra": 1})[0], 400)
        duplicate = b'{"username":"Motta","username":"Otro","hash":"x"}'
        self.assertEqual(self.request("/v1/cuenta", duplicate)[0], 400)
        nan = b'{"username":"Motta","hash":NaN}'
        self.assertEqual(self.request("/v1/cuenta", nan)[0], 400)
        self.assertEqual(self.request("/v1/cuenta", b'{}', {"Content-Type": "text/plain"})[0], 415)

    def test_limites_usuario_ip_y_global(self):
        for _ in range(5):
            self.assertEqual(self.request("/v1/cuenta", {"username": "Motta", "hash": "mal"})[0], 200)
        status, data = self.request("/v1/cuenta", {"username": "Motta", "hash": "mal"})
        self.assertEqual(status, 429)
        self.assertGreater(data["retry_after"], 0)

        limiter = swauth.RateLimiter(ip_limit=2, user_fail_limit=99, global_limit=99, now=lambda: 1000.0)
        self.assertIsNone(limiter.allow("1.2.3.4"))
        self.assertIsNone(limiter.allow("1.2.3.4"))
        self.assertGreater(limiter.allow("1.2.3.4"), 0)
        limiter = swauth.RateLimiter(ip_limit=99, user_fail_limit=99, global_limit=2, now=lambda: 1000.0)
        self.assertIsNone(limiter.allow("a"))
        self.assertIsNone(limiter.allow("b"))
        self.assertGreater(limiter.allow("c"), 0)

    def test_cf_ip_solo_se_acepta_desde_loopback(self):
        self.assertEqual(swauth.client_ip("127.0.0.1", "203.0.113.8"), "203.0.113.8")
        self.assertEqual(swauth.client_ip("10.0.0.2", "203.0.113.8"), "10.0.0.2")
        self.assertEqual(swauth.client_ip("127.0.0.1", "no-es-ip"), "127.0.0.1")

    def test_el_log_no_contiene_hash(self):
        secret = "hash-super-secreto"
        self.request("/v1/cuenta", {"username": "Motta", "hash": secret})
        output = self.log_output.getvalue()
        self.assertNotIn(secret, output)
        self.assertIn("bad_password", output)
        self.assertIn("Motta", output)

    def test_instalador_gestiona_tunel_y_limita_su_log(self):
        install = (ROOT / "install.sh").read_text(encoding="utf-8")
        uninstall = (ROOT / "uninstall.sh").read_text(encoding="utf-8")
        runner = (ROOT / "run_tunnel.sh").read_text(encoding="utf-8")
        self.assertIn('cp "$src_dir/run_tunnel.sh" "$install_dir/run_tunnel.sh"', install)
        self.assertIn("swauth-tunnel.lock", install)
        self.assertIn("run_tunnel.sh", install)
        self.assertIn("tunnel.log", install)
        self.assertIn("1048576", install)
        self.assertIn("# swauth-managed", install)
        self.assertIn('pkill -f "$install_dir/cloudflared tunnel --no-autoupdate', uninstall)
        self.assertIn(': > "$log"', runner)
        self.assertIn("exec \"$install_dir/cloudflared\" tunnel --no-autoupdate --url http://127.0.0.1:8765", runner)


if __name__ == "__main__":
    unittest.main()
