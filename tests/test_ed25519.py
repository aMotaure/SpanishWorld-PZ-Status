from __future__ import annotations

import base64
import json
import os
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import ed25519


class Ed25519Tests(unittest.TestCase):
    def test_rfc8032_vector_1(self) -> None:
        seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc4" "4449c5697b326919703bac031cae7f60")
        expected_public = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a" "0ee172f3daa62325af021a68f707511a")
        expected_sig = bytes.fromhex(
            "e5564300c360ac729086e2cc806e828a" "84877f1eb8e5d974d873e06522490155"
            "5fb8821590a33bacc61e39701cf9b46b" "d25bf5f0595bbe24655141438e7a100b"
        )
        self.assertEqual(ed25519.public_from_seed_pure(seed), expected_public)
        self.assertEqual(ed25519.sign_pure(seed, b""), expected_sig)
        self.assertTrue(ed25519.verify_pure(expected_public, b"", expected_sig))

    def test_status_signature_includes_domain(self) -> None:
        seed = bytes(range(32))
        payload = b'{"schema":1}'
        signature = ed25519.sign_status(seed, payload)
        public = ed25519.public_from_seed(seed)
        self.assertTrue(ed25519.verify(public, ed25519.STATUS_DOMAIN + payload, signature))
        self.assertFalse(ed25519.verify(public, payload, signature))
        self.assertEqual(len(base64.b64decode(ed25519.signature_b64(signature))), 64)

    def test_key_file_is_raw_seed_and_mode_600(self) -> None:
        with self.subTest("generate"):
            import tempfile
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "status.key"
                public = ed25519.ensure_key(path)
                self.assertEqual(len(path.read_bytes()), 32)
                self.assertEqual(len(base64.b64decode(public)), 32)
                if os.name != "nt":
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
