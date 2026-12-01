from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import swapi


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.config = self.root / "swapi.conf"
        self.config.write_text(json.dumps({
            "state_dir": str(self.state),
            "status_key": str(self.root / "status.key"),
        }), encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def call(self, *args: str) -> int:
        return swapi.main(["--config", str(self.config), *args])

    def test_maintenance_on_and_off(self) -> None:
        self.assertEqual(self.call("mantenimiento", "on", "--motivo", "Prueba"), 0)
        value = json.loads((self.state / "mantenimiento.json").read_text(encoding="utf-8"))
        self.assertEqual(value, {"active": True, "until": None, "message": "Prueba"})
        self.assertEqual(self.call("mantenimiento", "off"), 0)
        self.assertFalse(json.loads((self.state / "mantenimiento.json").read_text())["active"])

    def test_notice_add_and_remove(self) -> None:
        self.call("aviso", "add", "n1", "warn", "Titulo", "Texto", "--link", "discord")
        notices = json.loads((self.state / "avisos.json").read_text(encoding="utf-8"))
        self.assertEqual(notices[0]["id"], "n1")
        self.call("aviso", "rm", "n1")
        self.assertEqual(json.loads((self.state / "avisos.json").read_text()), [])

    @mock.patch("swapi.collect.run")
    def test_probar_is_dry_run_and_publicar_forces(self, run: mock.Mock) -> None:
        self.call("probar")
        run.assert_called_with(str(self.config), dry_run=True, force=True)
        run.reset_mock()
        self.call("publicar")
        run.assert_called_with(str(self.config), dry_run=False, force=True)


class ScriptTests(unittest.TestCase):
    def test_install_and_uninstall_contract(self) -> None:
        install = (ROOT / "install.sh").read_text(encoding="utf-8")
        uninstall = (ROOT / "uninstall.sh").read_text(encoding="utf-8")
        self.assertIn("mkdir -p \"$SWAPI_ROOT/state\" \"$SWAPI_ROOT/out\" \"$SWAPI_ROOT/secrets\"", install)
        self.assertIn("chmod 700", install)
        self.assertIn("python3 \"$APP_DIR/swapi.py\"", install)
        self.assertIn("--dry-run", install)
        self.assertNotIn("sha256", install.lower())
        self.assertIn("crontab", uninstall)
        self.assertNotIn("rm -r", uninstall)
        self.assertNotIn("rm -f", uninstall)


if __name__ == "__main__":
    unittest.main()
