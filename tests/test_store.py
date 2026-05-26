"""Tests for the mapper SQLite store."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from app.collector import _merge_rpc_and_p2p
from app.bitcoin_p2p import ProbeResult
from app.store import MapperStore


def _peer(bytes_sent: float = 0.0, bytes_recv: float = 0.0, host: str = "8.8.8.8") -> ProbeResult:
    r = ProbeResult(
        host=host,
        port=8333,
        source="rpc:getpeerinfo",
        depth=0,
        reachable=True,
        latency_ms=8.0,
        bytes_sent=bytes_sent,
        bytes_recv=bytes_recv,
    )
    r.enrichment = {"country_name": "United States"}
    return r


class StoreTests(unittest.TestCase):
    """Cover snapshot persistence and summaries."""

    def test_store_writes_snapshot_summary(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MapperStore(Path(temp_dir) / "mapper.sqlite3")
            result = ProbeResult(
                host="1.1.1.1",
                port=8333,
                source="test",
                depth=0,
                reachable=True,
                latency_ms=12.5,
            )
            result.enrichment = {"country_name": "Australia"}

            snapshot_id = store.write_snapshot("192.168.1.245", [result])
            summary = store.summary()

            self.assertGreater(snapshot_id, 0)
            self.assertEqual(summary["totals"]["total_nodes"], 1)
            self.assertEqual(summary["totals"]["reachable_nodes"], 1)

    def test_store_persists_traffic_and_country_aggregation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MapperStore(Path(temp_dir) / "mapper.sqlite3")
            result = _peer(bytes_sent=150.0, bytes_recv=300.0)

            store.write_snapshot("192.168.1.245", [result])
            nodes = store.latest_nodes(limit=10)
            countries = store.latest_traffic_by_country(limit=10)

            self.assertEqual(nodes[0]["bytes_sent"], 150.0)
            self.assertEqual(nodes[0]["bytes_recv"], 300.0)
            self.assertEqual(countries[0]["country_name"], "United States")
            self.assertEqual(countries[0]["bytes_sent"], 150.0)
            self.assertEqual(countries[0]["bytes_recv"], 300.0)

    def test_store_returns_multiple_open_trades_and_open_stats(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MapperStore(Path(temp_dir) / "mapper.sqlite3")
            store.open_trade(
                entry_price=50_000.0,
                quantity_btc=0.0002,
                quote_gbp=10.0,
                fee_open=0.06,
                paper_trade=True,
                opened_snapshot_id=101,
                opened_signal="BULLISH",
                opened_signal_detail="BULLISH - test",
                opened_proba_up=0.67,
                opened_zscore=2.1,
                opened_persistence=3,
            )
            store.open_trade(
                entry_price=51_000.0,
                quantity_btc=0.00019,
                quote_gbp=10.0,
                fee_open=0.06,
                paper_trade=True,
            )

            open_trades = store.get_open_trades()
            stats = store.trade_stats()

            self.assertEqual(len(open_trades), 2)
            self.assertEqual(stats["open_trades"], 2)
            self.assertAlmostEqual(stats["open_quote_gbp"], 20.0)
            self.assertAlmostEqual(stats["open_quantity_btc"], 0.00039)
            self.assertEqual(open_trades[0]["opened_snapshot_id"], 101)
            self.assertEqual(open_trades[0]["opened_signal"], "BULLISH")
            self.assertTrue(store.trade_exists_for_snapshot(101))
            self.assertFalse(store.trade_exists_for_snapshot(999))


class BandwidthDeltaTests(unittest.TestCase):
    """Verify per-cycle throughput delta computation."""

    def test_first_snapshot_delta_is_zero(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MapperStore(Path(temp_dir) / "mapper.sqlite3")
            store.write_snapshot("node", [_peer(bytes_sent=500_000.0, bytes_recv=1_000_000.0)])
            summary = store.summary()
            snap = summary["latest_snapshot"]
            self.assertEqual(snap["bw_delta_sent"], 0.0)
            self.assertEqual(snap["bw_delta_recv"], 0.0)

    def test_second_snapshot_delta_equals_difference(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MapperStore(Path(temp_dir) / "mapper.sqlite3")
            store.write_snapshot("node", [_peer(bytes_sent=500_000.0, bytes_recv=1_000_000.0)])
            store.write_snapshot("node", [_peer(bytes_sent=600_000.0, bytes_recv=1_200_000.0)])
            summary = store.summary()
            snap = summary["latest_snapshot"]
            self.assertAlmostEqual(snap["bw_delta_sent"], 100_000.0)
            self.assertAlmostEqual(snap["bw_delta_recv"], 200_000.0)

    def test_delta_clamps_to_zero_on_peer_churn(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MapperStore(Path(temp_dir) / "mapper.sqlite3")
            store.write_snapshot("node", [_peer(bytes_sent=1_000_000.0, bytes_recv=2_000_000.0)])
            # Peers disconnected and reconnected — cumulative totals dropped
            store.write_snapshot("node", [_peer(bytes_sent=50_000.0, bytes_recv=80_000.0)])
            summary = store.summary()
            snap = summary["latest_snapshot"]
            self.assertEqual(snap["bw_delta_sent"], 0.0)
            self.assertEqual(snap["bw_delta_recv"], 0.0)

    def test_bandwidth_history_total_bandwidth_uses_delta(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MapperStore(Path(temp_dir) / "mapper.sqlite3")
            store.write_snapshot("node", [_peer(bytes_sent=500_000.0, bytes_recv=1_000_000.0)])
            store.write_snapshot("node", [_peer(bytes_sent=650_000.0, bytes_recv=1_300_000.0)])
            history = store.bandwidth_history(limit=10)
            records = history["history"]
            self.assertEqual(len(records), 2)
            # First snapshot: delta = 0
            self.assertEqual(records[0]["total_bandwidth"], 0.0)
            # Second snapshot: delta = 150_000 + 300_000 = 450_000
            self.assertAlmostEqual(records[1]["total_bandwidth"], 450_000.0)

    def test_bandwidth_history_ma5_computed_over_deltas(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MapperStore(Path(temp_dir) / "mapper.sqlite3")
            # 6 snapshots with steady 100 KB/cycle throughput (cumulative grows by 100 KB each)
            for i in range(6):
                store.write_snapshot(
                    "node", [_peer(bytes_sent=float((i + 1) * 100_000), bytes_recv=0.0)]
                )
            history = store.bandwidth_history(limit=10)
            records = history["history"]
            # All delta values (except first) should be ~100_000
            for rec in records[1:]:
                self.assertAlmostEqual(rec["total_bandwidth"], 100_000.0, delta=1.0)
            # MA5 at last point should be ~100_000
            self.assertAlmostEqual(records[-1]["ma5"], 100_000.0, delta=1.0)

    def test_bandwidth_history_returns_delta_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MapperStore(Path(temp_dir) / "mapper.sqlite3")
            store.write_snapshot("node", [_peer(bytes_sent=200_000.0, bytes_recv=400_000.0)])
            store.write_snapshot("node", [_peer(bytes_sent=250_000.0, bytes_recv=500_000.0)])
            history = store.bandwidth_history(limit=10)
            last = history["history"][-1]
            self.assertIn("bw_delta_sent", last)
            self.assertIn("bw_delta_recv", last)
            self.assertAlmostEqual(last["bw_delta_sent"], 50_000.0)
            self.assertAlmostEqual(last["bw_delta_recv"], 100_000.0)


class MempoolSnapshotTests(unittest.TestCase):
    """Verify mempool telemetry persists cleanly across snapshots."""

    def test_store_persists_mempool_fields_in_latest_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MapperStore(Path(temp_dir) / "mapper.sqlite3")
            store.write_snapshot(
                "node",
                [_peer(bytes_sent=1_000.0, bytes_recv=2_000.0)],
                mempool={
                    "tx_count": 12,
                    "bytes": 48_000.0,
                    "usage_bytes": 65_000.0,
                    "total_fee_btc": 0.0042,
                    "unbroadcast_count": 1,
                },
            )

            snap = store.summary()["latest_snapshot"]

            self.assertEqual(snap["mempool_tx_count"], 12)
            self.assertEqual(snap["mempool_bytes"], 48_000.0)
            self.assertEqual(snap["mempool_usage_bytes"], 65_000.0)
            self.assertEqual(snap["mempool_total_fee_btc"], 0.0042)
            self.assertEqual(snap["mempool_unbroadcast_count"], 1)

    def test_mempool_history_returns_per_cycle_deltas(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MapperStore(Path(temp_dir) / "mapper.sqlite3")
            store.write_snapshot(
                "node",
                [_peer()],
                mempool={
                    "tx_count": 10,
                    "bytes": 40_000.0,
                    "usage_bytes": 55_000.0,
                    "total_fee_btc": 0.0030,
                    "unbroadcast_count": 0,
                },
            )
            store.write_snapshot(
                "node",
                [_peer()],
                mempool={
                    "tx_count": 16,
                    "bytes": 62_500.0,
                    "usage_bytes": 79_000.0,
                    "total_fee_btc": 0.0045,
                    "unbroadcast_count": 2,
                },
            )

            history = store.mempool_history(limit=10)["history"]

            self.assertEqual(len(history), 2)
            self.assertEqual(history[0]["mempool_tx_delta"], 0.0)
            self.assertEqual(history[1]["mempool_tx_delta"], 6)
            self.assertEqual(history[1]["mempool_bytes_delta"], 22_500.0)
            self.assertAlmostEqual(history[1]["mempool_total_fee_delta_btc"], 0.0015)


class MergeTests(unittest.TestCase):
    """Verify RPC byte counters survive merge with seeded probe results."""

    def test_rpc_seeded_probe_does_not_clear_rpc_bytes(self) -> None:
        rpc_record = ProbeResult(
            host="1.2.3.4",
            port=8333,
            source="rpc:getpeerinfo",
            depth=0,
            reachable=True,
            bytes_sent=1234.0,
            bytes_recv=5678.0,
        )
        probe_record = ProbeResult(
            host="1.2.3.4",
            port=8333,
            source="rpc-seeded-probe",
            depth=0,
            reachable=True,
            latency_ms=42.0,
            protocol_version=70016,
            user_agent="/Satoshi:31.0.0/",
        )

        merged = _merge_rpc_and_p2p([rpc_record, probe_record])

        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].source, "rpc:getpeerinfo")
        self.assertEqual(merged[0].bytes_sent, 1234.0)
        self.assertEqual(merged[0].bytes_recv, 5678.0)
        self.assertEqual(merged[0].latency_ms, 42.0)


if __name__ == "__main__":
    unittest.main()
