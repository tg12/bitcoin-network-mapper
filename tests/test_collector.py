"""Tests for collector startup cache hydration."""

from __future__ import annotations

import math
from pathlib import Path
import tempfile
import unittest

from app.bitcoin_p2p import ProbeResult
from app.collector import BitcoinNetworkCollector
from app.settings import Settings
from app.store import MapperStore


def _settings(root: Path) -> Settings:
    """Return minimal settings for a local collector test."""
    return Settings(
        bitcoin_node_host="bitcoind",
        bitcoin_node_port=8333,
        bitcoin_rpc_url=None,
        bitcoin_rpc_user=None,
        bitcoin_rpc_password=None,
        embedded_bitcoind_enabled=True,
        maxmind_db_root=root / "maxmind",
        storage_path=root / "mapper.sqlite3",
        collection_interval_seconds=600,
        request_timeout_seconds=4,
        crawl_depth=2,
        max_nodes_per_cycle=32,
        bootstrap_seeds=(),
        http_host="127.0.0.1",
        http_port=8080,
        log_level="INFO",
        app_log_path=root / "mapper.log",
        coinbase_api_key_name=None,
        coinbase_api_key_secret=None,
        trade_quote_gbp=10.0,
        profit_target_pct=1.5,
        stop_loss_pct=2.0,
        max_hold_hours=24,
        min_signal_hold_minutes=60,
        max_open_trades=3,
        paper_trade=True,
        paper_balance_gbp=100.0,
    )


def _probe(total_sent: float, total_recv: float) -> ProbeResult:
    result = ProbeResult(
        host="1.2.3.4",
        port=8333,
        source="rpc:getpeerinfo",
        depth=0,
        reachable=True,
        latency_ms=10.0,
        bytes_sent=total_sent,
        bytes_recv=total_recv,
    )
    result.enrichment = {"country_name": "Test"}
    return result


class CollectorStartupCacheTests(unittest.TestCase):
    """Verify persisted history rehydrates signal state on startup."""

    def test_collector_warms_prediction_cache_from_existing_history(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            settings = _settings(root)
            settings.maxmind_db_root.mkdir(parents=True, exist_ok=True)
            store = MapperStore(settings.storage_path)

            sent_total = 0.0
            recv_total = 0.0
            for i in range(70):
                sent_delta = 100_000.0 + 15_000.0 * (1.0 + math.sin(i * 0.35))
                recv_delta = 160_000.0 + 20_000.0 * (1.0 + math.cos(i * 0.27))
                sent_total += sent_delta
                recv_total += recv_delta
                price = 90_000.0 * math.exp(0.002 * i + 0.001 * math.sin(i * 0.3))
                store.write_snapshot(
                    "bitcoind",
                    [_probe(total_sent=sent_total, total_recv=recv_total)],
                    price_usd=price,
                )

            collector = BitcoinNetworkCollector(settings)

            self.assertEqual(collector.latest_cycle["status"], "cached")
            self.assertTrue(collector.latest_prediction)
            self.assertTrue(collector.latest_signal)
            self.assertTrue(collector.latest_prediction["trained"])
            self.assertEqual(
                collector.latest_signal["signal"],
                collector.latest_prediction["signal_short"],
            )
            self.assertEqual(
                collector.latest_signal["snapshot_id"],
                collector.store.summary()["latest_snapshot"]["id"],
            )


if __name__ == "__main__":
    unittest.main()
