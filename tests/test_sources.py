from __future__ import annotations

import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(ROOT))

import sources


class SourcesTests(unittest.TestCase):
    def test_ini_lists_and_settings(self) -> None:
        parsed = sources.read_ini(FIXTURES / "SpanishWorld.ini")
        self.assertEqual(parsed["workshop_items"], ["111", "222", "333"])
        self.assertEqual(parsed["mod_count"], 3)
        self.assertTrue(parsed["open"])
        self.assertEqual(parsed["max_players"], 64)

    def test_acf_timeupdated(self) -> None:
        self.assertEqual(sources.read_acf(FIXTURES / "appworkshop_108600.acf"), {
            "111": 1764555000, "222": 1764556000,
        })

    def test_proc_requires_game_server_and_instance(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            proc = Path(temp)
            for pid, cmdline in {
                "10": b"java\0zombie.network.GameServer\0/Rust/ProjectZomboid01\0",
                "11": b"java\0zombie.network.GameServer\0/home/amp/.ampdata/instances/Other\0",
                "12": b"java\0zombie.network.GameServer\0/home/amp/.ampdata/instances/ProjectZomboid01/project-zomboid/380870\0",
            }.items():
                (proc / pid).mkdir()
                (proc / pid / "cmdline").write_bytes(cmdline)
                (proc / pid / "stat").write_text(f"{pid} (java) S " + "0 " * 18 + "100 0", encoding="ascii")
            match = sources.find_pz_process(proc, "ProjectZomboid01")
            self.assertIsNotNone(match)
            self.assertEqual(match.pid, 12)

    def test_proc_matches_amp_container_by_server_name(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            proc = Path(temp)
            for pid, cmdline in {
                "20": b"/AMP/rust/RustDedicated\0-servername\0SpanishWorld\0",
                "21": b"/AMP/project-zomboid/380870/jre64/bin/java\0zombie.network.GameServer\0-servername\0Otro\0",
                "22": b"/AMP/project-zomboid/380870/jre64/bin/java\0zombie.network.GameServer\0-servername\0SpanishWorld\0",
            }.items():
                (proc / pid).mkdir()
                (proc / pid / "cmdline").write_bytes(cmdline)
                (proc / pid / "stat").write_text(f"{pid} (java) S " + "0 " * 18 + "100 0", encoding="ascii")
            match = sources.find_pz_process(proc, "ProjectZomboid01", "SpanishWorld")
            self.assertIsNotNone(match)
            self.assertEqual(match.pid, 22)

    def test_next_restart_uses_madrid_dst(self) -> None:
        value = sources.next_restart(dt.datetime(2026, 3, 29, 0, 30, tzinfo=dt.timezone.utc), [0, 6, 12, 18])
        self.assertEqual(value, dt.datetime(2026, 3, 29, 4, 0, tzinfo=dt.timezone.utc))


if __name__ == "__main__":
    unittest.main()
