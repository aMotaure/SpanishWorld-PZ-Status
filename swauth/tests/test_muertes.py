import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import swauth

PATRON = r"\]\s+user\s+(?P<player>.{1,48}?)\s+died at\s+\("
LINEA = "[01-12-26 21:42:45.493] user Xinaski died at (100,200,0) (non pvp).\n"


class MuertesTest(unittest.TestCase):
    def test_sin_historico_sin_repetir_y_tras_archivar(self):
        with tempfile.TemporaryDirectory() as tmp:
            logs = Path(tmp) / "Logs"
            logs.mkdir()
            viejo = logs / "2026-12-01_00-00_user.txt"
            viejo.write_text(LINEA, encoding="utf-8")
            estado = Path(tmp) / "estado.json"
            enviados = []
            self.assertEqual(swauth.run_death_wall(logs, estado, PATRON, enviados.append), 0)
            self.assertEqual(swauth.run_death_wall(logs, estado, PATRON, enviados.append), 0)
            nuevo = logs / "2026-12-02_09-00_user.txt"
            nuevo.write_text(LINEA.replace("Xinaski", "Bob"), encoding="utf-8")
            self.assertEqual(swauth.run_death_wall(logs, estado, PATRON, enviados.append), 1)
            carpeta = logs / "logs_2026-12-02_12-00"
            carpeta.mkdir()
            nuevo.rename(carpeta / nuevo.name)
            self.assertEqual(swauth.run_death_wall(logs, estado, PATRON, enviados.append), 0)
            self.assertEqual(len(enviados), 1)
            self.assertIn("Bob", enviados[0]["content"])
            self.assertNotIn("100", enviados[0]["content"])


if __name__ == "__main__":
    unittest.main()
