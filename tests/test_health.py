"""Tests for the pure health/staleness computation."""

from __future__ import annotations

from datetime import datetime, timezone
import unittest

from app.health import (
    DEFAULT_STARTUP_GRACE_SECONDS,
    STALE_BLOCK_SECONDS,
    STALE_RPC_IBD_SECONDS,
    STALE_RPC_SECONDS,
    STALE_SNAPSHOT_FLOOR_SECONDS,
    STALE_SNAPSHOT_INTERVAL_FACTOR,
    compute_health,
)

FIXED_NOW = 1_700_000_000.0
COLLECTION_INTERVAL = 600


def _iso(ts: float) -> str:
    """Serialise a Unix epoch timestamp as the store does — ISO UTC with Z."""
    return (
        datetime.fromtimestamp(ts, tz=timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _fresh_inputs(**overrides: object) -> dict[str, object]:
    base = {
        "now_ts": FIXED_NOW,
        "startup_ts": FIXED_NOW - 10_000,
        "last_snapshot_at_iso": _iso(FIXED_NOW - 120),
        "last_rpc_ok_ts": FIXED_NOW - 5,
        "last_block_time_ts": int(FIXED_NOW - 300),
        "collection_interval_seconds": COLLECTION_INTERVAL,
    }
    base.update(overrides)
    return base


class HealthTests(unittest.TestCase):
    """Cover the rollup logic for the three freshness checks."""

    def test_fresh_stack_is_ok(self) -> None:
        report = compute_health(**_fresh_inputs())
        self.assertTrue(report.ok)
        self.assertFalse(report.startup_grace)
        self.assertEqual({c.name for c in report.checks}, {"snapshot", "rpc", "block"})
        for check in report.checks:
            self.assertTrue(check.ok, msg=f"{check.name}: {check.detail}")

    def test_stale_snapshot_fails(self) -> None:
        # Snapshot is 3x the collection interval old — clearly stale.
        report = compute_health(
            **_fresh_inputs(
                last_snapshot_at_iso=_iso(FIXED_NOW - 3 * COLLECTION_INTERVAL),
            )
        )
        self.assertFalse(report.ok)
        snapshot_check = next(c for c in report.checks if c.name == "snapshot")
        self.assertFalse(snapshot_check.ok)
        expected_threshold = max(
            STALE_SNAPSHOT_FLOOR_SECONDS,
            STALE_SNAPSHOT_INTERVAL_FACTOR * COLLECTION_INTERVAL,
        )
        self.assertEqual(snapshot_check.threshold_seconds, expected_threshold)

    def test_snapshot_threshold_has_floor_at_short_intervals(self) -> None:
        # At a 10-second collection interval, threshold must be at least the floor
        # (60 s), not just 2 * 10 = 20 s, so occasional slow cycles don't false-fail.
        short_interval = 10
        report = compute_health(**_fresh_inputs(collection_interval_seconds=short_interval))
        snapshot_check = next(c for c in report.checks if c.name == "snapshot")
        self.assertEqual(snapshot_check.threshold_seconds, STALE_SNAPSHOT_FLOOR_SECONDS)
        # Snapshot 30s old should be ok at floor threshold of 60s.
        report2 = compute_health(
            **_fresh_inputs(
                collection_interval_seconds=short_interval,
                last_snapshot_at_iso=_iso(FIXED_NOW - 30),
            )
        )
        snap2 = next(c for c in report2.checks if c.name == "snapshot")
        self.assertTrue(snap2.ok)

    def test_stale_rpc_fails(self) -> None:
        # bitcoind hasn't answered RPC in 10 minutes.
        report = compute_health(**_fresh_inputs(last_rpc_ok_ts=FIXED_NOW - 600))
        self.assertFalse(report.ok)
        rpc_check = next(c for c in report.checks if c.name == "rpc")
        self.assertFalse(rpc_check.ok)
        self.assertEqual(rpc_check.threshold_seconds, STALE_RPC_SECONDS)

    def test_stale_block_fails(self) -> None:
        # Tip median time is 90 minutes old — chain is not advancing.
        report = compute_health(**_fresh_inputs(last_block_time_ts=int(FIXED_NOW - 90 * 60)))
        self.assertFalse(report.ok)
        block_check = next(c for c in report.checks if c.name == "block")
        self.assertFalse(block_check.ok)
        self.assertEqual(block_check.threshold_seconds, STALE_BLOCK_SECONDS)

    def test_cold_start_within_grace_is_ok(self) -> None:
        # Nothing has happened yet, but the process just started.
        report = compute_health(
            now_ts=FIXED_NOW,
            startup_ts=FIXED_NOW - 30,
            last_snapshot_at_iso=None,
            last_rpc_ok_ts=None,
            last_block_time_ts=None,
            collection_interval_seconds=COLLECTION_INTERVAL,
        )
        self.assertTrue(report.ok)
        self.assertTrue(report.startup_grace)

    def test_cold_start_past_grace_fails(self) -> None:
        # Past the grace window with still no data means something is wrong.
        report = compute_health(
            now_ts=FIXED_NOW,
            startup_ts=FIXED_NOW - DEFAULT_STARTUP_GRACE_SECONDS - 60,
            last_snapshot_at_iso=None,
            last_rpc_ok_ts=None,
            last_block_time_ts=None,
            collection_interval_seconds=COLLECTION_INTERVAL,
        )
        self.assertFalse(report.ok)
        self.assertFalse(report.startup_grace)
        for check in report.checks:
            self.assertFalse(check.ok)
            self.assertIsNone(check.age_seconds)

    def test_as_dict_is_serialisable(self) -> None:
        report = compute_health(**_fresh_inputs())
        payload = report.as_dict()
        # These fields are what the frontend banner and Docker healthcheck
        # rely on — keep them stable.
        self.assertIn("ok", payload)
        self.assertIn("checks", payload)
        self.assertIn("startup_grace", payload)
        self.assertIn("advisories", payload)
        self.assertEqual(
            {c["name"] for c in payload["checks"]},
            {"snapshot", "rpc", "block"},
        )
        for check in payload["checks"]:
            self.assertIn("ok", check)
            self.assertIn("age_seconds", check)
            self.assertIn("threshold_seconds", check)
            self.assertIn("detail", check)
        self.assertEqual(payload["advisories"], [])

    def test_ibd_mode_block_check_passes_when_tip_is_old(self) -> None:
        # Node is in IBD with a tip from two years ago — block check must pass.
        TWO_YEARS_AGO = int(FIXED_NOW - 2 * 365 * 24 * 3600)
        report = compute_health(**_fresh_inputs(last_block_time_ts=TWO_YEARS_AGO, ibd=True))
        block_check = next(c for c in report.checks if c.name == "block")
        self.assertTrue(block_check.ok)
        self.assertIn("IBD", block_check.detail)
        self.assertEqual(len(report.advisories), 1)
        self.assertEqual(report.advisories[0].name, "node_sync")
        self.assertIn("transaction-derived signal", report.advisories[0].detail)
        self.assertTrue(report.ok)

    def test_ibd_mode_rpc_threshold_is_extended(self) -> None:
        # During IBD, an RPC gap of 2 minutes (> STALE_RPC_SECONDS but < STALE_RPC_IBD_SECONDS)
        # should not fail the rpc check.
        two_min_ago = FIXED_NOW - 120
        report = compute_health(
            **_fresh_inputs(
                last_rpc_ok_ts=two_min_ago,
                last_block_time_ts=int(FIXED_NOW - 2 * 365 * 24 * 3600),
                ibd=True,
            )
        )
        rpc_check = next(c for c in report.checks if c.name == "rpc")
        self.assertTrue(rpc_check.ok)
        self.assertEqual(rpc_check.threshold_seconds, STALE_RPC_IBD_SECONDS)

    def test_ibd_mode_rpc_still_fails_when_truly_stale(self) -> None:
        # During IBD, 10-minute RPC gap exceeds even the extended threshold.
        report = compute_health(
            **_fresh_inputs(
                last_rpc_ok_ts=FIXED_NOW - 600,
                last_block_time_ts=int(FIXED_NOW - 2 * 365 * 24 * 3600),
                ibd=True,
            )
        )
        rpc_check = next(c for c in report.checks if c.name == "rpc")
        self.assertFalse(rpc_check.ok)

    def test_non_ibd_stale_block_still_fails(self) -> None:
        # ibd=False: block check must behave as before.
        report = compute_health(
            **_fresh_inputs(last_block_time_ts=int(FIXED_NOW - 90 * 60), ibd=False)
        )
        block_check = next(c for c in report.checks if c.name == "block")
        self.assertFalse(block_check.ok)

    def test_iso_without_z_suffix_is_accepted(self) -> None:
        # Defensive: older store rows may have been written without the Z.
        raw = _iso(FIXED_NOW - 60).replace("Z", "+00:00")
        report = compute_health(**_fresh_inputs(last_snapshot_at_iso=raw))
        self.assertTrue(report.ok)

    def test_malformed_iso_is_treated_as_missing(self) -> None:
        report = compute_health(**_fresh_inputs(last_snapshot_at_iso="not-a-date"))
        snapshot_check = next(c for c in report.checks if c.name == "snapshot")
        self.assertIsNone(snapshot_check.age_seconds)


if __name__ == "__main__":
    unittest.main()
