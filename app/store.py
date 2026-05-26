"""SQLite storage for mapper snapshots and node state."""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import contextmanager
from datetime import datetime, timezone
import sqlite3
from pathlib import Path

from app.bitcoin_p2p import ProbeResult


def utc_now() -> str:
    """Return an ISO 8601 UTC timestamp."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class MapperStore:
    """Persistent store for network observations."""

    def __init__(self, path: Path) -> None:
        """Prepare a SQLite-backed store at the provided path."""
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def connect(self) -> sqlite3.Connection:
        """Yield a configured database connection."""
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS trades (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    status          TEXT    NOT NULL DEFAULT 'open',
                    opened_at       TEXT    NOT NULL,
                    opened_snapshot_id INTEGER,
                    opened_signal   TEXT,
                    opened_signal_detail TEXT,
                    opened_proba_up REAL,
                    opened_zscore   REAL,
                    opened_persistence INTEGER,
                    closed_at       TEXT,
                    entry_price     REAL    NOT NULL,
                    exit_price      REAL,
                    quantity_btc    REAL    NOT NULL,
                    quote_gbp       REAL    NOT NULL,
                    fee_open        REAL,
                    fee_close       REAL,
                    pnl_gbp         REAL,
                    pnl_pct         REAL,
                    close_reason    TEXT,
                    order_id_buy    TEXT,
                    order_id_sell   TEXT,
                    paper_trade     INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    source_node_host TEXT NOT NULL,
                    node_count INTEGER NOT NULL,
                    reachable_count INTEGER NOT NULL,
                    avg_latency_ms REAL,
                    total_bytes_sent REAL,
                    total_bytes_recv REAL,
                    bw_delta_sent REAL,
                    bw_delta_recv REAL,
                    mempool_tx_count INTEGER,
                    mempool_bytes REAL,
                    mempool_usage_bytes REAL,
                    mempool_total_fee_btc REAL,
                    mempool_unbroadcast_count INTEGER,
                    price_usd REAL
                );

                CREATE TABLE IF NOT EXISTS nodes (
                    address TEXT NOT NULL,
                    port INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    first_seen TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    last_snapshot_id INTEGER NOT NULL,
                    reachable INTEGER NOT NULL,
                    latency_ms REAL,
                    protocol_version INTEGER,
                    user_agent TEXT,
                    services INTEGER,
                    block_height INTEGER,
                    bytes_sent REAL,
                    bytes_recv REAL,
                    error TEXT,
                    country_iso TEXT,
                    country_name TEXT,
                    city_name TEXT,
                    latitude REAL,
                    longitude REAL,
                    asn INTEGER,
                    asn_org TEXT,
                    PRIMARY KEY (address, port)
                );

                CREATE TABLE IF NOT EXISTS observations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    snapshot_id INTEGER NOT NULL,
                    address TEXT NOT NULL,
                    port INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    depth INTEGER NOT NULL,
                    reachable INTEGER NOT NULL,
                    latency_ms REAL,
                    protocol_version INTEGER,
                    user_agent TEXT,
                    services INTEGER,
                    block_height INTEGER,
                    bytes_sent REAL,
                    bytes_recv REAL,
                    error TEXT,
                    country_iso TEXT,
                    country_name TEXT,
                    city_name TEXT,
                    latitude REAL,
                    longitude REAL,
                    asn INTEGER,
                    asn_org TEXT,
                    observed_at TEXT NOT NULL,
                    FOREIGN KEY(snapshot_id) REFERENCES snapshots(id)
                );
                """
            )
            self._ensure_column(conn, "snapshots", "total_bytes_sent", "REAL")
            self._ensure_column(conn, "snapshots", "total_bytes_recv", "REAL")
            self._ensure_column(conn, "snapshots", "bw_delta_sent", "REAL")
            self._ensure_column(conn, "snapshots", "bw_delta_recv", "REAL")
            self._ensure_column(conn, "snapshots", "mempool_tx_count", "INTEGER")
            self._ensure_column(conn, "snapshots", "mempool_bytes", "REAL")
            self._ensure_column(conn, "snapshots", "mempool_usage_bytes", "REAL")
            self._ensure_column(conn, "snapshots", "mempool_total_fee_btc", "REAL")
            self._ensure_column(conn, "snapshots", "mempool_unbroadcast_count", "INTEGER")
            self._ensure_column(conn, "snapshots", "price_usd", "REAL")
            self._ensure_column(conn, "trades", "opened_snapshot_id", "INTEGER")
            self._ensure_column(conn, "trades", "opened_signal", "TEXT")
            self._ensure_column(conn, "trades", "opened_signal_detail", "TEXT")
            self._ensure_column(conn, "trades", "opened_proba_up", "REAL")
            self._ensure_column(conn, "trades", "opened_zscore", "REAL")
            self._ensure_column(conn, "trades", "opened_persistence", "INTEGER")
            self._ensure_column(conn, "nodes", "bytes_sent", "REAL")
            self._ensure_column(conn, "nodes", "bytes_recv", "REAL")
            self._ensure_column(conn, "observations", "bytes_sent", "REAL")
            self._ensure_column(conn, "observations", "bytes_recv", "REAL")

    def _ensure_column(
        self, conn: sqlite3.Connection, table_name: str, column_name: str, column_type: str
    ) -> None:
        """Add a column when older databases are missing it."""
        columns = {
            row["name"] for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        }
        if column_name not in columns:
            conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}")

    def write_snapshot(
        self,
        source_node_host: str,
        results: Iterable[ProbeResult],
        price_usd: float | None = None,
        mempool: dict[str, object] | None = None,
    ) -> int:
        """Persist a snapshot and return its identifier."""
        records = list(results)
        observed_at = utc_now()
        reachable = [record for record in records if record.reachable]
        avg_latency_ms = None
        if reachable:
            avg_latency_ms = sum(record.latency_ms or 0.0 for record in reachable) / len(reachable)
        total_bytes_sent = sum(record.bytes_sent or 0.0 for record in records)
        total_bytes_recv = sum(record.bytes_recv or 0.0 for record in records)

        mempool = mempool or {}

        with self.connect() as conn:
            prev = conn.execute(
                "SELECT total_bytes_sent, total_bytes_recv FROM snapshots ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if prev is not None:
                bw_delta_sent = max(0.0, total_bytes_sent - (prev["total_bytes_sent"] or 0.0))
                bw_delta_recv = max(0.0, total_bytes_recv - (prev["total_bytes_recv"] or 0.0))
            else:
                bw_delta_sent = 0.0
                bw_delta_recv = 0.0

            cursor = conn.execute(
                """
                INSERT INTO snapshots (
                    created_at,
                    source_node_host,
                    node_count,
                    reachable_count,
                    avg_latency_ms,
                    total_bytes_sent,
                    total_bytes_recv,
                    bw_delta_sent,
                    bw_delta_recv,
                    mempool_tx_count,
                    mempool_bytes,
                    mempool_usage_bytes,
                    mempool_total_fee_btc,
                    mempool_unbroadcast_count,
                    price_usd
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    observed_at,
                    source_node_host,
                    len(records),
                    len(reachable),
                    avg_latency_ms,
                    total_bytes_sent,
                    total_bytes_recv,
                    bw_delta_sent,
                    bw_delta_recv,
                    mempool.get("tx_count"),
                    mempool.get("bytes"),
                    mempool.get("usage_bytes"),
                    mempool.get("total_fee_btc"),
                    mempool.get("unbroadcast_count"),
                    price_usd,
                ),
            )
            snapshot_id = int(cursor.lastrowid)

            for record in records:
                enrichment = getattr(record, "enrichment", {})
                conn.execute(
                    """
                    INSERT INTO observations (
                        snapshot_id,
                        address,
                        port,
                        source,
                        depth,
                        reachable,
                        latency_ms,
                        protocol_version,
                        user_agent,
                        services,
                        block_height,
                        bytes_sent,
                        bytes_recv,
                        error,
                        country_iso,
                        country_name,
                        city_name,
                        latitude,
                        longitude,
                        asn,
                        asn_org,
                        observed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        snapshot_id,
                        record.host,
                        record.port,
                        record.source,
                        record.depth,
                        int(record.reachable),
                        record.latency_ms,
                        record.protocol_version,
                        record.user_agent,
                        record.services,
                        record.block_height,
                        record.bytes_sent,
                        record.bytes_recv,
                        record.error,
                        enrichment.get("country_iso"),
                        enrichment.get("country_name"),
                        enrichment.get("city_name"),
                        enrichment.get("latitude"),
                        enrichment.get("longitude"),
                        enrichment.get("asn"),
                        enrichment.get("asn_org"),
                        observed_at,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO nodes (
                        address,
                        port,
                        source,
                        first_seen,
                        last_seen,
                        last_snapshot_id,
                        reachable,
                        latency_ms,
                        protocol_version,
                        user_agent,
                        services,
                        block_height,
                        bytes_sent,
                        bytes_recv,
                        error,
                        country_iso,
                        country_name,
                        city_name,
                        latitude,
                        longitude,
                        asn,
                        asn_org
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(address, port) DO UPDATE SET
                        source=excluded.source,
                        last_seen=excluded.last_seen,
                        last_snapshot_id=excluded.last_snapshot_id,
                        reachable=excluded.reachable,
                        latency_ms=excluded.latency_ms,
                        protocol_version=excluded.protocol_version,
                        user_agent=excluded.user_agent,
                        services=excluded.services,
                        block_height=excluded.block_height,
                        bytes_sent=COALESCE(excluded.bytes_sent, bytes_sent),
                        bytes_recv=COALESCE(excluded.bytes_recv, bytes_recv),
                        error=excluded.error,
                        country_iso=excluded.country_iso,
                        country_name=excluded.country_name,
                        city_name=excluded.city_name,
                        latitude=excluded.latitude,
                        longitude=excluded.longitude,
                        asn=excluded.asn,
                        asn_org=excluded.asn_org
                    """,
                    (
                        record.host,
                        record.port,
                        record.source,
                        observed_at,
                        observed_at,
                        snapshot_id,
                        int(record.reachable),
                        record.latency_ms,
                        record.protocol_version,
                        record.user_agent,
                        record.services,
                        record.block_height,
                        record.bytes_sent,
                        record.bytes_recv,
                        record.error,
                        enrichment.get("country_iso"),
                        enrichment.get("country_name"),
                        enrichment.get("city_name"),
                        enrichment.get("latitude"),
                        enrichment.get("longitude"),
                        enrichment.get("asn"),
                        enrichment.get("asn_org"),
                    ),
                )
        return snapshot_id

    def summary(self) -> dict[str, object]:
        """Return the latest mapper summary."""
        with self.connect() as conn:
            snapshot = conn.execute(
                """
                SELECT
                    id,
                    created_at,
                    source_node_host,
                    node_count,
                    reachable_count,
                    avg_latency_ms,
                    COALESCE(total_bytes_sent, 0) AS total_bytes_sent,
                    COALESCE(total_bytes_recv, 0) AS total_bytes_recv,
                    COALESCE(bw_delta_sent, 0) AS bw_delta_sent,
                    COALESCE(bw_delta_recv, 0) AS bw_delta_recv,
                    mempool_tx_count,
                    mempool_bytes,
                    mempool_usage_bytes,
                    mempool_total_fee_btc,
                    mempool_unbroadcast_count,
                    price_usd
                FROM snapshots
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()
            counts = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_nodes,
                    SUM(CASE WHEN reachable = 1 THEN 1 ELSE 0 END) AS reachable_nodes
                FROM nodes
                """
            ).fetchone()
            countries = conn.execute(
                """
                SELECT
                    COALESCE(country_iso, '') AS country_iso,
                    COALESCE(country_name, 'Unknown') AS country_name,
                    COUNT(*) AS node_count
                FROM nodes
                GROUP BY country_iso, COALESCE(country_name, 'Unknown')
                ORDER BY node_count DESC, country_name ASC
                LIMIT 12
                """
            ).fetchall()
        return {
            "latest_snapshot": dict(snapshot) if snapshot else None,
            "totals": dict(counts) if counts else {"total_nodes": 0, "reachable_nodes": 0},
            "top_countries": [dict(row) for row in countries],
        }

    def latest_nodes(self, limit: int = 500) -> list[dict[str, object]]:
        """Return the latest node view for the dashboard."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    address,
                    port,
                    source,
                    first_seen,
                    last_seen,
                    reachable,
                    latency_ms,
                    protocol_version,
                    user_agent,
                    services,
                    block_height,
                    bytes_sent,
                    bytes_recv,
                    error,
                    country_iso,
                    country_name,
                    city_name,
                    latitude,
                    longitude,
                    asn,
                    asn_org
                FROM nodes
                ORDER BY reachable DESC, last_seen DESC, latency_ms ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def latest_nodes_with_traffic(self, limit: int = 500) -> list[dict[str, object]]:
        """Return current node records that have traffic telemetry."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    address,
                    port,
                    source,
                    first_seen,
                    last_seen,
                    reachable,
                    latency_ms,
                    protocol_version,
                    user_agent,
                    services,
                    block_height,
                    bytes_sent,
                    bytes_recv,
                    error,
                    country_iso,
                    country_name,
                    city_name,
                    latitude,
                    longitude,
                    asn,
                    asn_org
                FROM nodes
                WHERE bytes_sent IS NOT NULL OR bytes_recv IS NOT NULL
                ORDER BY (COALESCE(bytes_sent, 0) + COALESCE(bytes_recv, 0)) DESC,
                         last_seen DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def snapshot_history(self, limit: int = 50) -> list[dict[str, object]]:
        """Return recent snapshot history."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    id,
                    created_at,
                    node_count,
                    reachable_count,
                    avg_latency_ms,
                    total_bytes_sent,
                    total_bytes_recv,
                    mempool_tx_count,
                    mempool_bytes,
                    mempool_usage_bytes,
                    mempool_total_fee_btc,
                    mempool_unbroadcast_count,
                    price_usd
                FROM snapshots
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def bandwidth_history(self, limit: int = 100) -> dict[str, object]:
        """Return snapshot bandwidth time series with moving averages and linear trend."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT id, created_at,
                       COALESCE(total_bytes_sent, 0) AS total_bytes_sent,
                       COALESCE(total_bytes_recv, 0) AS total_bytes_recv,
                       COALESCE(bw_delta_sent, 0) AS bw_delta_sent,
                       COALESCE(bw_delta_recv, 0) AS bw_delta_recv,
                       mempool_tx_count,
                       mempool_bytes,
                       mempool_usage_bytes,
                       mempool_total_fee_btc,
                       mempool_unbroadcast_count,
                       node_count, reachable_count, price_usd
                FROM snapshots
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        records: list[dict[str, object]] = [dict(r) for r in reversed(rows)]

        for rec in records:
            rec["total_bandwidth"] = (rec["bw_delta_sent"] or 0.0) + (rec["bw_delta_recv"] or 0.0)

        for window in (5, 10):
            key = f"ma{window}"
            for i, rec in enumerate(records):
                window_slice = records[max(0, i - window + 1) : i + 1]
                values = [r["total_bandwidth"] for r in window_slice]
                rec[key] = sum(values) / len(values) if values else 0.0

        trend_window = min(10, len(records))
        slope = 0.0
        trend_pct = 0.0
        if trend_window >= 2:
            recent = [r["total_bandwidth"] for r in records[-trend_window:]]
            n = len(recent)
            mean_x = (n - 1) / 2.0
            mean_y = sum(recent) / n
            num = sum((i - mean_x) * (recent[i] - mean_y) for i in range(n))
            den = sum((i - mean_x) ** 2 for i in range(n))
            slope = num / den if den else 0.0
            trend_pct = (slope / mean_y * 100.0) if mean_y > 1.0 else 0.0

        if abs(trend_pct) < 1.0:
            trend_direction = "flat"
        elif trend_pct > 0:
            trend_direction = "up"
        else:
            trend_direction = "down"

        return {
            "trend_direction": trend_direction,
            "trend_pct": round(trend_pct, 2),
            "history": records,
        }

    def mempool_history(self, limit: int = 100) -> dict[str, object]:
        """Return snapshot mempool time series with simple per-cycle deltas."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    id,
                    created_at,
                    mempool_tx_count,
                    mempool_bytes,
                    mempool_usage_bytes,
                    mempool_total_fee_btc,
                    mempool_unbroadcast_count,
                    price_usd
                FROM snapshots
                WHERE mempool_tx_count IS NOT NULL
                   OR mempool_bytes IS NOT NULL
                   OR mempool_usage_bytes IS NOT NULL
                   OR mempool_total_fee_btc IS NOT NULL
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        records: list[dict[str, object]] = [dict(r) for r in reversed(rows)]
        prev_tx_count: float | None = None
        prev_bytes: float | None = None
        prev_fee_btc: float | None = None

        for rec in records:
            tx_count = rec.get("mempool_tx_count")
            mempool_bytes = rec.get("mempool_bytes")
            fee_btc = rec.get("mempool_total_fee_btc")

            if isinstance(tx_count, (int, float)) and prev_tx_count is not None:
                rec["mempool_tx_delta"] = tx_count - prev_tx_count
            else:
                rec["mempool_tx_delta"] = 0.0

            if isinstance(mempool_bytes, (int, float)) and prev_bytes is not None:
                rec["mempool_bytes_delta"] = mempool_bytes - prev_bytes
            else:
                rec["mempool_bytes_delta"] = 0.0

            if isinstance(fee_btc, (int, float)) and prev_fee_btc is not None:
                rec["mempool_total_fee_delta_btc"] = fee_btc - prev_fee_btc
            else:
                rec["mempool_total_fee_delta_btc"] = 0.0

            prev_tx_count = float(tx_count) if isinstance(tx_count, (int, float)) else prev_tx_count
            prev_bytes = (
                float(mempool_bytes) if isinstance(mempool_bytes, (int, float)) else prev_bytes
            )
            prev_fee_btc = float(fee_btc) if isinstance(fee_btc, (int, float)) else prev_fee_btc

        return {"history": records}

    # ── Trade CRUD ────────────────────────────────────────────────────────────

    def open_trade(
        self,
        entry_price: float,
        quantity_btc: float,
        quote_gbp: float,
        fee_open: float,
        paper_trade: bool,
        opened_snapshot_id: int | None = None,
        opened_signal: str = "",
        opened_signal_detail: str = "",
        opened_proba_up: float | None = None,
        opened_zscore: float | None = None,
        opened_persistence: int | None = None,
        order_id_buy: str = "",
    ) -> int:
        """Insert a new open trade and return its id."""
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO trades
                    (status, opened_at, opened_snapshot_id, opened_signal,
                     opened_signal_detail, opened_proba_up, opened_zscore,
                     opened_persistence, entry_price, quantity_btc, quote_gbp,
                     fee_open, paper_trade, order_id_buy)
                VALUES ('open', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    utc_now(),
                    opened_snapshot_id,
                    opened_signal,
                    opened_signal_detail,
                    opened_proba_up,
                    opened_zscore,
                    opened_persistence,
                    entry_price,
                    quantity_btc,
                    quote_gbp,
                    fee_open,
                    int(paper_trade),
                    order_id_buy,
                ),
            )
            return int(cur.lastrowid)

    def trade_exists_for_snapshot(self, snapshot_id: int) -> bool:
        """Return True when a trade was already opened from the given snapshot."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM trades WHERE opened_snapshot_id = ? LIMIT 1",
                (snapshot_id,),
            ).fetchone()
        return row is not None

    def close_trade(
        self,
        trade_id: int,
        exit_price: float,
        fee_close: float,
        pnl_gbp: float,
        pnl_pct: float,
        close_reason: str,
        order_id_sell: str = "",
    ) -> None:
        """Mark an open trade as closed with exit details."""
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE trades SET
                    status        = 'closed',
                    closed_at     = ?,
                    exit_price    = ?,
                    fee_close     = ?,
                    pnl_gbp       = ?,
                    pnl_pct       = ?,
                    close_reason  = ?,
                    order_id_sell = ?
                WHERE id = ?
                """,
                (
                    utc_now(),
                    exit_price,
                    fee_close,
                    pnl_gbp,
                    pnl_pct,
                    close_reason,
                    order_id_sell,
                    trade_id,
                ),
            )

    def get_open_trade(self) -> dict[str, object] | None:
        """Return the most recent open trade, or None."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM trades WHERE status = 'open' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def get_open_trades(self, limit: int | None = None) -> list[dict[str, object]]:
        """Return open trades oldest-first."""
        with self.connect() as conn:
            sql = "SELECT * FROM trades WHERE status = 'open' ORDER BY id ASC"
            params: tuple[object, ...] = ()
            if limit is not None:
                sql += " LIMIT ?"
                params = (limit,)
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def trade_history(self, limit: int = 50) -> list[dict[str, object]]:
        """Return recent trades newest-first."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM trades ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def trade_stats(self) -> dict[str, object]:
        """Aggregate P&L and fee stats across all closed trades."""
        with self.connect() as conn:
            closed_row = conn.execute(
                """
                SELECT
                    COUNT(*)                                                       AS total_trades,
                    SUM(CASE WHEN pnl_gbp > 0 THEN 1 ELSE 0 END)                 AS winning_trades,
                    COALESCE(SUM(pnl_gbp), 0.0)                                   AS total_pnl_gbp,
                    COALESCE(AVG(pnl_pct), 0.0)                                   AS avg_pnl_pct,
                    COALESCE(SUM(COALESCE(fee_open, 0.0) + COALESCE(fee_close, 0.0)), 0.0)
                                                                                   AS total_fees_gbp
                FROM trades
                WHERE status = 'closed'
                """
            ).fetchone()
            open_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS open_trades,
                    COALESCE(SUM(quote_gbp), 0.0) AS open_quote_gbp,
                    COALESCE(SUM(quantity_btc), 0.0) AS open_quantity_btc
                FROM trades
                WHERE status = 'open'
                """
            ).fetchone()
        open_stats = (
            dict(open_row)
            if open_row
            else {
                "open_trades": 0,
                "open_quote_gbp": 0.0,
                "open_quantity_btc": 0.0,
            }
        )
        if not closed_row or closed_row["total_trades"] == 0:
            return {
                "total_trades": 0,
                "winning_trades": 0,
                "total_pnl_gbp": 0.0,
                "avg_pnl_pct": 0.0,
                "total_fees_gbp": 0.0,
                "win_rate": 0.0,
                **open_stats,
            }
        d = dict(closed_row)
        d["win_rate"] = (
            round(d["winning_trades"] / d["total_trades"], 3) if d["total_trades"] else 0.0
        )
        d.update(open_stats)
        return d

    def latest_traffic_by_country(self, limit: int = 20) -> list[dict[str, object]]:
        """Return current byte totals grouped by country."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    COALESCE(country_name, 'Unknown') AS country_name,
                    SUM(COALESCE(bytes_sent, 0)) AS bytes_sent,
                    SUM(COALESCE(bytes_recv, 0)) AS bytes_recv,
                    COUNT(*) AS node_count
                FROM nodes
                WHERE bytes_sent IS NOT NULL OR bytes_recv IS NOT NULL
                GROUP BY COALESCE(country_name, 'Unknown')
                ORDER BY (SUM(COALESCE(bytes_sent, 0)) + SUM(COALESCE(bytes_recv, 0))) DESC,
                         country_name ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]
