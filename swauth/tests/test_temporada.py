import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import swauth


def con(stamp, message, user):
    return f'[{stamp}] message="{message}" username="{user}"\n'


class TemporadaTest(unittest.TestCase):
    def test_solo_cuenta_desde_el_inicio_de_temporada(self):
        with tempfile.TemporaryDirectory() as tmp:
            logs = Path(tmp)
            (logs / "a_connections.txt").write_text(
                con("05-11-26 10:00:00.000", "player-connect", "Ana") + con("05-11-26 20:00:00.000", "receive-disconnect", "Ana")
                + con("07-11-26 10:00:00.000", "player-connect", "Ana") + con("07-11-26 12:00:00.000", "receive-disconnect", "Ana"),
                encoding="utf-8")
            (logs / "a_user.txt").write_text(
                "[05-11-26 11:00:00.000] user Ana died at (1,2,0) (non pvp).\n"
                "[07-11-26 11:00:00.000] user Ana died at (1,2,0) (non pvp).\n", encoding="utf-8")
            (logs / "export.json").write_text('{"schema":1,"players":[{"usuario":"Ana","tiempo":9999999,"zombis":5000,"km":900}]}', encoding="utf-8")
            store = swauth.CommunityStore(str(logs / "c.db"), "", (), 0, str(logs / "export.json"), str(logs), "2026-11-06 17:57")
            profile = store.profile("ana")
            self.assertEqual((profile["tiempo_jugado_horas"], profile["muertes"]), (2.0, 1))
            self.assertNotIn("zombis", profile)
            self.assertEqual(sorted(store.ranking("Ana")["categorias"]), ["muertes", "tiempo_jugado_horas"])

    def test_perklog_da_habilidades_y_horas_sin_posiciones(self):
        with tempfile.TemporaryDirectory() as tmp:
            logs = Path(tmp)
            (logs / "a_PerkLog.txt").write_text(
                "[07-11-26 10:00:00.000] [76561198000000000][Ana][100,200,0][Cooking=2, Axe=0][Hours Survived: 40].\n"
                "[07-11-26 11:00:00.000] [76561198000000000][Ana][101,201,0][Level Changed][Axe][3][Hours Survived: 44].\n", encoding="utf-8")
            data = swauth.perk_stats(logs, "2026-11-06 17:57")["ana"]
            self.assertEqual((data["perks"], data["hours"]), ({"Cooking": 2, "Axe": 3}, 44))
            self.assertNotIn("100", str(data))

    def test_conectados_solo_los_que_no_se_han_ido(self):
        with tempfile.TemporaryDirectory() as tmp:
            logs = Path(tmp)
            (logs / "a_connections.txt").write_text(
                con("07-11-26 10:00:00.000", "player-connect", "Ana") + con("07-11-26 10:01:00.000", "player-connect", "Bob")
                + con("07-11-26 10:02:00.000", "connection-lost", "Bob"), encoding="utf-8")
            self.assertEqual(swauth.online_now(logs), ["Ana"])

    def test_novedades_solo_enlaces_de_redes_propias(self):
        xml = (b'<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">'
               b'<entry><yt:videoId>abc123XYZ_-</yt:videoId><title>Video</title><published>2026-10-18T01:00:00+00:00</published></entry></feed>')
        self.assertEqual(swauth.parse_youtube(xml)[0]["url"], "https://www.youtube.com/watch?v=abc123XYZ_-")
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "n.json"
            f.write_text('[{"titulo":"Evento","url":"https://discord.gg/XVmdp2uetP"},{"titulo":"Malo","url":"https://ejemplo.com/x"}]', encoding="utf-8")
            self.assertEqual([i["titulo"] for i in swauth.manual_news(f)], ["Evento"])

    def test_que_ve_otro_segun_los_dos_ajustes(self):
        ficha = {"jugador": "Ana", "ropa": ["Gorro"], "equipo": [], "aspecto": {"f": True}, "perks": {"Axe": 3}}
        for completa, ropa in ((True, True), (True, False), (False, True), (False, False)):
            community = swauth.CommunityStore.__new__(swauth.CommunityStore)
            community.visible = lambda _i, v=completa: v
            community.clothes_visible = lambda _i, v=ropa: v
            community.profile = lambda _n: dict(ficha)
            got = community.profile_for("Ana", False)
            if completa and ropa:
                self.assertEqual(got, ficha)
            elif completa:
                self.assertEqual(sorted(got), ["jugador", "perks"])
            elif ropa:
                self.assertEqual(sorted(got), ["aspecto", "equipo", "jugador", "parcial", "ropa"])
            else:
                self.assertEqual(got, "oculta")
            self.assertEqual(community.profile_for("Ana", True), ficha)


if __name__ == "__main__":
    unittest.main()
