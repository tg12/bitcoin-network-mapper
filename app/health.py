"""Stack health and staleness detection.

Exposes a pure function (``compute_health``) that rolls three freshness
signals into a single health report:

* ``snapshot`` — age of the most recently written snapshot, vs the configured
  collection interval. Detects a stalled collector loop.
* ``rpc`` — seconds since the last successful Bitcoin Core RPC round trip.
  Detects a frozen or disappearing bitcoind even when the container is still
  technically up.
* ``block`` — age of the current best-block median time. Detects a wedged
  node that is responding to RPC but not making progress (or a network
  partition).

The function is deliberately pure and side-effect free so Docker healthcheck,
the ``/api/health`` endpoint, and the dashboard banner all derive the same
verdict from the same inputs.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

STALE_SNAPSHOT_INTERVAL_FACTOR = 2
STALE_SNAPSHOT_FLOOR_SECONDS = 60  # minimum threshold regardless of collection interval
STALE_RPC_SECONDS = 60
STALE_RPC_IBD_SECONDS = 300  # bitcoind is CPU/IO-bound during IBD; occasional timeouts expected
STALE_BLOCK_SECONDS = 45 * 60
DEFAULT_STARTUP_GRACE_SECONDS = 180


@dataclass(frozen=True, slots=True)
class HealthCheck:
    """One freshness probe."""

    name: str
    ok: bool
    age_seconds: float | None
    threshold_seconds: float | None
    detail: str


@dataclass(frozen=True, slots=True)
class HealthAdvisory:
    """A non-fatal operator-facing readiness advisory."""

    name: str
    severity: str
    title: str
    detail: str


@dataclass(frozen=True, slots=True)
class HealthReport:
    """Aggregated stack health, rolled up across individual checks."""

    ok: bool
    startup_grace: bool
    uptime_seconds: float
    checks: list[HealthCheck] = field(default_factory=list)
    advisories: list[HealthAdvisory] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        """Return a JSON-serialisable view."""
        return {
            "ok": self.ok,
            "startup_grace": self.startup_grace,
            "uptime_seconds": round(self.uptime_seconds, 1),
            "checks": [asdict(c) for c in self.checks],
            "advisories": [asdict(a) for a in self.advisories],
        }


def _parse_iso(ts: str | None) -> float | None:
    """Parse an ISO-8601 UTC timestamp into a Unix epoch float, or None."""
    if not ts:
        return None
    try:
        value = ts.replace("Z", "+00:00")
        return datetime.fromisoformat(value).astimezone(timezone.utc).timestamp()
    except (ValueError, TypeError):
        return None


def compute_health(
    now_ts: float,
    startup_ts: float,
    last_snapshot_at_iso: str | None,
    last_rpc_ok_ts: float | None,
    last_block_time_ts: int | float | None,
    collection_interval_seconds: int,
    startup_grace_seconds: int = DEFAULT_STARTUP_GRACE_SECONDS,
    ibd: bool | None = None,
) -> HealthReport:
    """Roll freshness signals into a health report.

    During the startup grace window, checks that have never produced data yet
    (no snapshot, no successful RPC) pass as ``ok`` so the container is not
    marked unhealthy during a legitimate cold start. Once data has been
    observed at least once, the grace window no longer masks staleness.

    When ``ibd=True`` the embedded node is in Initial Block Download. In that
    state the chain tip is intentionally behind current time (can be months or
    years), so the block-tip age check is bypassed. The RPC staleness threshold
    is also relaxed because bitcoind is CPU/IO-bound during sync and occasional
    call timeouts are expected.
    """
    uptime = max(0.0, now_ts - startup_ts)
    in_grace = uptime < startup_grace_seconds

    snap_threshold = max(
        STALE_SNAPSHOT_FLOOR_SECONDS,
        STALE_SNAPSHOT_INTERVAL_FACTOR * max(1, collection_interval_seconds),
    )
    snap_ts = _parse_iso(last_snapshot_at_iso)
    if snap_ts is None:
        snap_age: float | None = None
        snap_ok = in_grace
        snap_detail = (
            "No snapshot written yet (startup grace)"
            if in_grace
            else "No snapshot written — collector loop has never completed a cycle"
        )
    else:
        snap_age = max(0.0, now_ts - snap_ts)
        snap_ok = snap_age <= snap_threshold
        if snap_ok:
            snap_detail = f"Snapshot {int(snap_age)}s old (<= {int(snap_threshold)}s)"
        else:
            snap_detail = (
                f"Snapshot {int(snap_age)}s old (> {int(snap_threshold)}s) "
                "— collector loop is not completing cycles"
            )

    rpc_threshold = STALE_RPC_IBD_SECONDS if ibd else STALE_RPC_SECONDS
    if last_rpc_ok_ts is None:
        rpc_age: float | None = None
        rpc_ok = in_grace
        rpc_detail = (
            "No successful RPC call yet (startup grace)"
            if in_grace
            else "No successful RPC call observed — bitcoind unreachable from mapper"
        )
    else:
        rpc_age = max(0.0, now_ts - last_rpc_ok_ts)
        rpc_ok = rpc_age <= rpc_threshold
        if rpc_ok:
            suffix = " (IBD mode)" if ibd else ""
            rpc_detail = f"Last RPC OK {int(rpc_age)}s ago{suffix}"
        else:
            rpc_detail = (
                f"Last RPC OK {int(rpc_age)}s ago (> {rpc_threshold}s) "
                "— bitcoind appears frozen or unreachable"
            )

    if last_block_time_ts is None:
        block_age: float | None = None
        block_ok = in_grace
        block_detail = (
            "No block time observed yet (startup grace)"
            if in_grace
            else "No block time available — bitcoind not producing getblockchaininfo"
        )
    elif ibd:
        # During IBD the tip is intentionally behind current time; not a fault.
        block_age = max(0.0, now_ts - float(last_block_time_ts))
        block_ok = True
        hours_behind = int(block_age // 3600)
        block_detail = f"IBD in progress — tip {hours_behind}h behind current time (expected)"
    else:
        block_age = max(0.0, now_ts - float(last_block_time_ts))
        block_ok = block_age <= STALE_BLOCK_SECONDS
        if block_ok:
            block_detail = f"Tip median time {int(block_age)}s old"
        else:
            block_detail = (
                f"Tip median time {int(block_age)}s old (> {STALE_BLOCK_SECONDS}s) "
                "— chain tip is not advancing"
            )

    checks = [
        HealthCheck("snapshot", snap_ok, snap_age, snap_threshold, snap_detail),
        HealthCheck("rpc", rpc_ok, rpc_age, rpc_threshold, rpc_detail),
        HealthCheck("block", block_ok, block_age, STALE_BLOCK_SECONDS, block_detail),
    ]
    advisories: list[HealthAdvisory] = []
    if ibd:
        advisories.append(
            HealthAdvisory(
                name="node_sync",
                severity="warning",
                title="Node Syncing",
                detail=(
                    "Initial Block Download is still in progress. "
                    "Do not use transaction-derived signal or mempool state yet."
                ),
            )
        )
    overall_ok = all(c.ok for c in checks)
    return HealthReport(
        ok=overall_ok,
        startup_grace=in_grace,
        uptime_seconds=uptime,
        checks=checks,
        advisories=advisories,
    )
