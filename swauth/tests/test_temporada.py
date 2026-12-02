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


if __name__ == "__main__":
    unittest.main()
