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
from unittest import mock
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
        self.mods_db = root / "mods.db"
        self.ini = root / "SpanishWorld.ini"
        self.ini.write_text("WorkshopItems=123;999\n", encoding="utf-8")
        self.pzrank = root / "PzRank_export.json"
        self.pzrank.write_text(json.dumps({"players": [
            {"name": "Motta", "global": {"zombies": 20, "survivalHours": 4, "deaths": 1,
              "distance": {"totalKm": 8.5}, "playMinutes": 180}, "x": 100, "y": 200},
            {"name": "Ana", "global": {"zombies": 40, "survivalHours": 2, "deaths": 3,
              "distance": {"totalKm": 3}, "playMinutes": 60}}
        ]}), encoding="utf-8")
        self.swp_export = root / "SWP_export.json"
        self.swp_export.write_text(json.dumps({"schema": 1, "players": [{
            "usuario": "Ana", "titulo": "Guardiana", "genero": "f", "icono": "b_rosa",
            "descripcion": "Exploradora", "faccion": "San Valdes", "tiempo": 7200,
            "vivo": 48, "vivoMax": 72, "muertes": 4, "zombis": 99, "mutantes": 3,
            "bandidos": 2, "km": 12.5, "perks": {"Aiming": 6},
            "mayorPez": {"cm": 81, "nombre": "Lucio"}, "ultimaConexion": 1770000000
        }]}), encoding="utf-8")
        self.norms = root / "normas.md"
        self.community_db = root / "community.db"
        cfg = swauth.Config(str(self.db), str(self.logs), "SpanishWorld", "127.0.0.1", 0, 2048, 2.0, 600,
                            str(self.mods_db), str(self.ini), 50.0, ("Motta",), str(self.pzrank),
                            str(self.community_db), str(self.norms), False, ("Motta",), str(self.swp_export))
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

    def add_mod(self, workshop_id):
        con = sqlite3.connect(self.mods_db)
        con.execute("INSERT INTO mods(workshop_id,titulo,url,autor,identidad,fecha) VALUES(?,?,?,?,?,?)",
                    (workshop_id, "Prueba", "https://steamcommunity.com/sharedfiles/filedetails/?id=" + workshop_id,
                     "Motta", "motta", "2026-12-02"))
        con.commit(); con.close()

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

        limiter = swauth.RateLimiter(global_limit=2, now=lambda: 1000.0)
        self.assertIsNone(limiter.retry("a", "u1", "x"))
        self.assertIsNone(limiter.retry("b", "u2", "x"))
        self.assertGreater(limiter.retry("c", "u3", "x"), 0)

    def test_con_la_clave_correcta_no_hay_limite_aunque_otro_falle(self):
        limiter = swauth.RateLimiter(now=lambda: 1000.0)
        limiter.succeeded("Ana", "buena")
        for _ in range(30):
            limiter.failed("Ana", "mala", "1.2.3.4")
        for _ in range(2000):
            self.assertIsNone(limiter.retry("1.2.3.4", "ana", "buena"))
        self.assertGreater(limiter.retry("1.2.3.4", "Ana", "otra"), 0)
        self.assertGreater(limiter.retry("1.2.3.4", "Bob", "x"), 0)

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
        self.assertIn("death_wall.py", install)
        self.assertIn("death-wall.lock", install)
        self.assertIn('pkill -f "$install_dir/cloudflared tunnel --no-autoupdate', uninstall)
        self.assertIn(': > "$log"', runner)
        self.assertIn("exec \"$install_dir/cloudflared\" tunnel --no-autoupdate --url http://127.0.0.1:8765", runner)

    def test_lista_permisos_y_bd_del_juego_solo_lectura(self):
        calls = []
        original = sqlite3.connect
        def traced(database, *args, **kwargs):
            calls.append((str(database), kwargs.copy()))
            return original(database, *args, **kwargs)
        with mock.patch.object(swauth.sqlite3, "connect", side_effect=traced):
            status, data = self.request("/v1/mods/lista", {"username": "Motta", "hash": "hash-correcto"})
        self.assertEqual(status, 200)
        self.assertTrue(data["yo"]["staff"])
        self.assertTrue(data["yo"]["puede"])
        self.assertEqual(data["mods"], [])
        self.assertTrue(any("mode=ro" in database and options.get("uri") is True for database, options in calls))

    def test_usuario_sin_50_horas_solo_puede_listar(self):
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO whitelist VALUES(?, ?, ?, ?, ?)", ("Ana", "h", "SpanishWorld", "", "765"))
        con.commit(); con.close()
        self.assertEqual(self.request("/v1/mods/lista", {"username": "Ana", "hash": "h"})[0], 200)
        status, data = self.request("/v1/mods/votar", {"username": "Ana", "hash": "h", "id": 1, "voto": 1})
        self.assertEqual((status, data["error"]), (403, "insufficient_hours"))
        status, data = self.request("/v1/mods/estado", {"username": "Ana", "hash": "h", "id": 1,
                                                         "estado": "aceptado", "motivo": "no"})
        self.assertEqual((status, data["error"]), (403, "staff_only"))

    def test_un_voto_por_steamid_y_staff_cambia_estado(self):
        self.add_mod("123")
        self.request("/v1/mods/votar", {"username": "Motta", "hash": "hash-correcto", "id": 1, "voto": 1})
        self.request("/v1/mods/votar", {"username": "Motta", "hash": "hash-correcto", "id": 1, "voto": -1})
        data = self.request("/v1/mods/lista", {"username": "Motta", "hash": "hash-correcto"})[1]
        self.assertEqual((data["mods"][0]["a_favor"], data["mods"][0]["en_contra"]), (0, 1))
        self.assertEqual(self.request("/v1/mods/estado", {"username": "Motta", "hash": "hash-correcto", "id": 1,
                                                          "estado": "estudio", "motivo": "Revisando"})[0], 200)

    def test_propuesta_valida_steam_y_rechaza_url_invalida(self):
        self.assertEqual(self.request("/v1/mods/proponer", {"username": "Motta", "hash": "hash-correcto", "url": "https://evil.test/1"})[1]["error"], "invalid_url")
        payload = {"response": {"publishedfiledetails": [{"consumer_app_id": 108600, "file_type": 0,
                   "title": "Mod seguro", "preview_url": "https://images.steamusercontent.com/a.jpg", "subscriptions": 12, "tags": []}]}}
        response = mock.MagicMock(); response.__enter__.return_value.read.return_value = json.dumps(payload).encode()
        original = urllib.request.urlopen
        def fake_open(req, *args, **kwargs):
            return response if req.full_url.startswith("https://api.steampowered.com/") else original(req, *args, **kwargs)
        with mock.patch.object(swauth.urllib.request, "urlopen", side_effect=fake_open):
            status, data = self.request("/v1/mods/proponer", {"username": "Motta", "hash": "hash-correcto", "url": "123456"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])

    def test_identidad_steam_comparte_un_solo_voto(self):
        con = sqlite3.connect(self.db)
        con.executemany("INSERT INTO whitelist VALUES(?, ?, ?, ?, ?)", [("A", "a", "SpanishWorld", "", "765"), ("B", "b", "SpanishWorld", "", "765")])
        con.commit(); con.close(); self.app.hours.values = {"a": 50, "b": 50}
        self.add_mod("555")
        self.request("/v1/mods/votar", {"username": "A", "hash": "a", "id": 1, "voto": 1})
        self.request("/v1/mods/votar", {"username": "B", "hash": "b", "id": 1, "voto": -1})
        data = self.request("/v1/mods/lista", {"username": "A", "hash": "a"})[1]
        self.assertEqual((data["mods"][0]["a_favor"], data["mods"][0]["en_contra"]), (0, 1))

    def test_limite_diario_de_comentarios(self):
        self.add_mod("777")
        for number in range(20):
            self.app.mods.comment(1, "765", "Ana", f"Comentario {number}")
        with self.assertRaisesRegex(ValueError, "comment_limit"):
            self.app.mods.comment(1, "765", "Ana", "Uno más")

    def test_limite_de_tres_propuestas_diarias(self):
        today = swauth.datetime.date.today().isoformat()
        con = sqlite3.connect(self.mods_db)
        for number in range(3):
            con.execute("INSERT INTO mods(workshop_id,titulo,url,autor,identidad,fecha) VALUES(?,?,?,?,?,?)",
                        (f"90{number}", "Prueba", "https://steamcommunity.com/", "Motta", "motta", today))
        con.commit(); con.close()
        status, data = self.request("/v1/mods/proponer", {"username": "Motta", "hash": "hash-correcto", "url": "999999"})
        self.assertEqual((status, data["error"]), (400, "proposal_limit"))

    def _temporada(self):
        data = {"schema": 1, "players": [
            {"usuario": "Ana", "perks": {"Aiming": 6}, "zombis": 5000, "temporada": {"zombis": 99, "km": 3, "vivo": 10}},
            {"usuario": "Motta", "temporada": {"zombis": 500}}]}
        self.swp_export.write_text(json.dumps(data), encoding="utf-8")
        self.app.community.cached_at = 0

    def test_clasificacion_excluye_staff_y_usa_contadores_de_temporada(self):
        self._temporada()
        status, data = self.request("/v1/clasificacion", {"username": "Motta", "hash": "hash-correcto"})
        self.assertEqual(status, 200)
        self.assertEqual(data["categorias"]["zombis"]["top"], [{"posicion": 1, "jugador": "Ana", "valor": 5000.0}])
        self.assertEqual(data["categorias"]["zombis"]["yo"], {"posicion": 2, "jugador": "Motta", "valor": 500.0})

    def test_ficha_privada_propia_y_visibilidad(self):
        self._temporada()
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO whitelist VALUES(?, ?, ?, ?, ?)", ("Ana", "h", "SpanishWorld", "", "765"))
        con.commit(); con.close()
        own = self.request("/v1/ficha", {"username": "Ana", "hash": "h", "jugador": "Ana"})
        self.assertEqual(own[1]["ficha"]["zombis"], 5000.0)
        self.assertEqual(own[1]["ficha"]["perks"], {"Aiming": 6})
        abierta = self.request("/v1/ficha", {"username": "Motta", "hash": "hash-correcto", "jugador": "Ana"})
        self.assertEqual(abierta[1]["ficha"]["perks"], {"Aiming": 6})
        self.request("/v1/ficha/visibilidad", {"username": "Ana", "hash": "h", "mostrar": False})
        hidden = self.request("/v1/ficha", {"username": "Motta", "hash": "hash-correcto", "jugador": "Ana"})
        self.assertEqual(hidden[1]["ficha"]["perks"], {"Aiming": 6})
        self.assertEqual(self.request("/v1/ficha/visibilidad", {"username": "Ana", "hash": "h", "mostrar": True})[1], {"ok": True, "mostrar": True})
        shown = self.request("/v1/ficha", {"username": "Motta", "hash": "hash-correcto", "jugador": "Ana"})
        self.assertNotIn("x", shown[1]["ficha"])

    def test_normas_y_galeria_apagada(self):
        self.assertEqual(self.request("/v1/normas", {"username": "Motta", "hash": "hash-correcto"})[1]["texto"], "Aun no publicadas")
        self.norms.write_text("# Normas\n- Respeta", encoding="utf-8")
        self.assertIn("Respeta", self.request("/v1/normas", {"username": "Motta", "hash": "hash-correcto"})[1]["texto"])
        self.assertEqual(self.request("/v1/galeria/lista", {"username": "Motta", "hash": "hash-correcto"})[0], 404)


if __name__ == "__main__":
    unittest.main()
