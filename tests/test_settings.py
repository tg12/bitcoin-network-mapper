"""Tests for runtime settings loading."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from app.settings import load_settings


class SettingsTests(unittest.TestCase):
    """Verify env-driven runtime mode selection."""

    def test_embedded_bitcoind_enabled_defaults_true(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            settings = load_settings()
        self.assertTrue(settings.embedded_bitcoind_enabled)
        self.assertEqual(settings.min_signal_hold_minutes, 60)

    def test_embedded_bitcoind_can_be_disabled(self) -> None:
        env = {
            "EMBEDDED_BITCOIND_ENABLED": "false",
            "BITCOIN_NODE_HOST": "192.168.1.245",
            "BITCOIN_RPC_URL": "http://192.168.1.245:8332/",
            "BITCOIN_RPC_USER": "bw",
            "BITCOIN_RPC_PASSWORD": "bw",
        }
        with patch.dict(os.environ, env, clear=True):
            settings = load_settings()
        self.assertFalse(settings.embedded_bitcoind_enabled)
        self.assertEqual(settings.bitcoin_node_host, "192.168.1.245")
        self.assertEqual(settings.bitcoin_rpc_url, "http://192.168.1.245:8332/")


if __name__ == "__main__":
    unittest.main()
