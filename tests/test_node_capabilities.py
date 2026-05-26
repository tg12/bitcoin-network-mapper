"""Tests for node capability classification."""

from __future__ import annotations

import unittest

from app.collector import assess_node_capabilities


class NodeCapabilityTests(unittest.TestCase):
    """Verify the mapper distinguishes live RPC from transaction readiness."""

    def test_ibd_node_is_not_transaction_ready(self) -> None:
        capabilities = assess_node_capabilities(
            blockchain={"initialblockdownload": True},
            network={"connections": 8},
            mempool={"size": 120},
            index_info={"txindex": {"synced": False}},
        )

        self.assertTrue(capabilities["network_observation_ready"])
        self.assertFalse(capabilities["transaction_observation_ready"])
        self.assertFalse(capabilities["price_proxy_ready"])
        self.assertIn("initial_block_download", capabilities["constraints"])

    def test_synced_node_with_mempool_is_price_proxy_ready(self) -> None:
        capabilities = assess_node_capabilities(
            blockchain={"initialblockdownload": False},
            network={"connections": 12},
            mempool={"size": 3_500},
            index_info={"txindex": {"synced": True}},
        )

        self.assertTrue(capabilities["network_observation_ready"])
        self.assertTrue(capabilities["transaction_observation_ready"])
        self.assertTrue(capabilities["historical_tx_lookup_ready"])
        self.assertTrue(capabilities["price_proxy_ready"])
        self.assertEqual(capabilities["constraints"], [])

    def test_synced_node_without_txindex_retains_live_observation_only(self) -> None:
        capabilities = assess_node_capabilities(
            blockchain={"initialblockdownload": False},
            network={"connections": 12},
            mempool={"size": 2_000},
            index_info={},
        )

        self.assertTrue(capabilities["transaction_observation_ready"])
        self.assertFalse(capabilities["historical_tx_lookup_ready"])
        self.assertTrue(capabilities["price_proxy_ready"])
        self.assertIn("txindex_not_synced", capabilities["constraints"])


if __name__ == "__main__":
    unittest.main()
