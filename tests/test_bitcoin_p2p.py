"""Tests for Bitcoin P2P helpers."""

from __future__ import annotations

import struct
import unittest

from app.bitcoin_p2p import parse_addr_payload


class BitcoinP2PTests(unittest.TestCase):
    """Cover payload parsing helpers."""

    def test_parse_addr_payload_extracts_ipv4_mapped_addresses(self) -> None:
        payload = b"\x01"
        payload += struct.pack("<I", 1_700_000_000)
        payload += struct.pack("<Q", 1)
        payload += bytes.fromhex("00000000000000000000ffff08080808")
        payload += struct.pack(">H", 8333)

        nodes = parse_addr_payload(payload, source="test", depth=1)

        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0].host, "8.8.8.8")
        self.assertEqual(nodes[0].port, 8333)


if __name__ == "__main__":
    unittest.main()
