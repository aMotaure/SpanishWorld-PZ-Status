from __future__ import annotations

import base64
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parents[2]
sys.path.insert(0, str(ROOT))

import collect
import ed25519


class CollectTests(unittest.TestCase):
    def payload(self) -> dict:
        return collect.make_payload(
            seq=1764590000,
            issued_at=dt.datetime(2026, 12, 1, 10, tzinfo=dt.timezone.utc),
            server={"state": "up", "since": "2026-12-01T06:03:12Z", "players": 12,
                    "max_players": 64, "game_version": "42.22", "mod_count": 313,
                    "open": True, "last_wipe": None},
            restart={"next_at": "2026-12-01T11:00:00Z", "kind": "scheduled", "reason": None,
                     "schedule": {"tz": "Europe/Madrid", "hours": [0, 6, 12, 18]}},
            maintenance={"active": False, "until": None, "message": None},
            mods={"checked_at": "2026-12-01T10:00:00Z", "loaded_at": "2026-12-01T06:03:12Z",
                  "pending": ["3834741758"], "items": {"3834741758": [1764555000, 1764588000]}},
            notices=[],
        )

    def test_envelope_exact_format_and_signature(self) -> None:
        seed = bytes(range(32))
        payload = self.payload()
        envelope = collect.make_envelope(payload, "st1", seed)
        self.assertEqual(list(envelope), ["format", "key_id", "payload", "sig"])
        self.assertEqual(envelope["format"], "sw-status/1")
        self.assertIsInstance(envelope["payload"], str)
        self.assertEqual(json.loads(envelope["payload"]), payload)
        signature = base64.b64decode(envelope["sig"])
        self.assertTrue(ed25519.verify(ed25519.public_from_seed(seed),
                                     ed25519.STATUS_DOMAIN + envelope["payload"].encode(), signature))

    def test_cross_parse_launcher_when_available(self) -> None:
        serverstatus_path = WORKSPACE / "SWLauncher" / "swl" / "serverstatus.py"
        if not serverstatus_path.exists():
            self.skipTest("SWLauncher/swl/serverstatus.py no existe")
        sys.path.insert(0, str(WORKSPACE / "SWLauncher"))
        from swl import serverstatus
        seed = bytes(range(32))
        payload_text = json.dumps(self.payload(), ensure_ascii=False, separators=(",", ":"))
        signature = ed25519.sign_pure(seed, ed25519.STATUS_DOMAIN + payload_text.encode("utf-8"))
        envelope = {"format": "sw-status/1", "key_id": "st1", "payload": payload_text,
                    "sig": base64.b64encode(signature).decode("ascii")}
        raw = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode()
        key = base64.b64encode(ed25519.public_from_seed(seed)).decode()
        parsed = serverstatus.parse(raw, {"status": {"keys": [key]}, "links": {}})
        self.assertEqual(parsed.data, self.payload())

    def test_publish_policy_ignores_players_seq_and_issued_at(self) -> None:
        old = self.payload()
        new = json.loads(json.dumps(old))
        new["seq"] += 1
        new["issued_at"] = "2026-12-01T10:01:00Z"
        new["server"]["players"] = 13
        self.assertFalse(collect.materially_changed(old, new))
        new["server"]["state"] = "down"
        self.assertTrue(collect.materially_changed(old, new))

    @mock.patch("collect.publish_git.publish")
    @mock.patch("collect.gather")
    def test_dry_run_does_not_mark_as_published(self, gather: mock.Mock, publish: mock.Mock) -> None:
        gather.return_value = self.payload()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            key = root / "status.key"
            key.write_bytes(bytes(range(32)))
            cfg = root / "swapi.conf"
            cfg.write_text(json.dumps({
                "state_dir": str(root / "state"), "output_path": str(root / "out/pz-status.json"),
                "status_key": str(key), "key_id": "st1", "git": {},
            }), encoding="utf-8")
            collect.run(str(cfg), dry_run=True, force=True)
            self.assertFalse((root / "state/publicacion.json").exists())
            self.assertFalse((root / "state/ultimo_payload.json").exists())
            publish.assert_not_called()
            collect.run(str(cfg), dry_run=False, force=True)
            publish.assert_called_once()
            self.assertTrue((root / "state/publicacion.json").exists())


if __name__ == "__main__":
    unittest.main()
