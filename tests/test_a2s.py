from __future__ import annotations

import struct
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import a2s


class A2STests(unittest.TestCase):
    def test_parse_info_packet(self) -> None:
        packet = (b"\xff\xff\xff\xffI\x11SpanishWorld\0map\0pz\0Project Zomboid\0" +
                  struct.pack("<H", 16261) + bytes((12, 64, 0)) + b"d\x00l\x00")
        info = a2s.parse_info(packet)
        self.assertEqual((info.name, info.players, info.max_players), ("SpanishWorld", 12, 64))

    def test_parse_rules_packet(self) -> None:
        packet = b"\xff\xff\xff\xffE" + struct.pack("<H", 3) + (
            b"version\x0042.22\x00modcount\x00313\x00open\x001\x00")
        self.assertEqual(a2s.parse_rules(packet), {"version": "42.22", "modcount": "313", "open": "1"})


if __name__ == "__main__":
    unittest.main()
