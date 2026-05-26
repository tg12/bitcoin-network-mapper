# Bitcoin Network Mapper — API Reference

Base URL: `http://localhost:8088`

All responses are JSON. All timestamps are ISO 8601 UTC (`2026-04-19T10:30:00Z`).

`GET /api/health` can now return both liveness and readiness information:
- `ok=false` means the stack is unhealthy and data freshness is compromised.
- `ok=true` with a non-empty `advisories` array means the stack is alive but not
  fully ready for a specific workflow yet, such as transaction-derived signal
  while the Bitcoin node is still syncing.

---

## Signal & Prediction

### `GET /api/signal`

**Lightweight endpoint for upstream integration.** Returns the latest cached ML signal.
Updated once per collection cycle — safe to poll at any frequency. No model retraining
on request.

Use `snapshot_id` as a deduplication key: if it matches your last poll, nothing has changed.

```json
{
  "snapshot_id": 142,
  "snapshot_at": "2026-04-19T10:30:00Z",
  "trained": true,
  "gated": false,
  "signal": "BULLISH",
  "signal_detail": "BULLISH — bandwidth anomaly suggests upward pressure  |  Z=+2.3  persist=3 bars",
  "proba_up": 0.671,
  "zscore": 2.31,
  "persistence": 3,
  "anomaly": true,
  "lookahead_cycles": 6,
  "lookahead_seconds": 3600,
  "wf_accuracy": 0.64,
  "wf_fired_precision": 0.68,
  "wf_fired_mean_return_pct": 0.041,
  "n_samples": 187,
  "message": ""
}
```

| Field | Type | Description |
|---|---|---|
| `snapshot_id` | int\|null | Collection cycle this signal was computed from. Null before first cycle. |
| `snapshot_at` | str\|null | UTC timestamp of that collection cycle. |
| `trained` | bool | `false` until MIN_SAMPLES (50) priced cycles are collected (~8 hours at default 10-min interval). |
| `gated` | bool | `true` when the model is deliberately silent. See gating rules below. |
| `signal` | str | `"BULLISH"` \| `"BEARISH"` \| `"NEUTRAL"` \| `"WAIT"` |
| `signal_detail` | str | Human-readable explanation including Z-score and persistence. |
| `proba_up` | float | P(BTC price higher in `lookahead_cycles`). Returns `0.5` when gated. Range 0–1. |
| `zscore` | float | Bandwidth Z-score vs 20-cycle rolling baseline. The anomaly signal. |
| `persistence` | int | Consecutive cycles at `\|zscore\| >= 1.5`. |
| `anomaly` | bool | `true` when `\|zscore\| >= 1.5`. Convenience field. |
| `lookahead_cycles` | int | Prediction horizon in collection cycles (default 6). |
| `lookahead_seconds` | int | Prediction horizon in seconds (`lookahead_cycles × COLLECTION_INTERVAL_SECONDS`). |
| `wf_accuracy` | float\|null | Walk-forward accuracy across validation folds. Null until trained. |
| `wf_fired_precision` | float\|null | Precision on fired (non-gated) signals in walk-forward evaluation. |
| `wf_fired_mean_return_pct` | float\|null | Mean signed P&L on fired signals in walk-forward (%). Positive = correct direction. |
| `n_samples` | int | Priced snapshots in history used for training. |
| `message` | str | Non-empty when not trained — explains how many more cycles are needed. |

**Gating rules** — `gated: true` and `proba_up: 0.5` when either:
- `|zscore| < 1.5` (normal network regime, no anomaly)
- `persistence < 2` (anomaly present but single-bar only — too noisy to act on)

**Signal thresholds** (only applied when not gated):
- `proba_up > 0.62` → `BULLISH`
- `proba_up < 0.38` → `BEARISH`
- Otherwise → `NEUTRAL`

**Cold start:** The model needs 50 priced cycles before it trains. At the default
600-second interval that is ~8 hours. At 60-second intervals it is ~50 minutes.
While accumulating, `trained: false`, `signal: "WAIT"`, and `message` shows progress.

---

### `GET /api/prediction`

Full ML diagnostics including rolling probability history and event study. Intended for
the dashboard. The default dashboard request (`limit=200`) is served from the
collector's per-cycle cache, so normal polling does not retrain the model.
Non-default `limit` values are computed on demand. Use `/api/signal` for
lightweight integration polling.

Query params:
- `limit` — number of historical snapshots to train on (default 200, min 30, max 1000)

Response includes everything in `/api/signal` plus:

| Field | Type | Description |
|---|---|---|
| `signal_short` | str | Same as `signal` in `/api/signal` |
| `wf_accuracy_std` | float | Std-dev of walk-forward accuracy across folds |
| `wf_brier_mean` | float | Mean Brier score (0 = perfect, 0.25 = random) |
| `wf_fired_n` | int | Total signals fired across all walk-forward folds |
| `wf_fired_med_pct` | float | Median signed P&L on fired signals (%) |
| `wf_fired_worst` | float | Worst single outcome on a fired signal (%) |
| `wf_bull_ret_pct` | float | Mean return on bullish calls (%) |
| `wf_bear_ret_pct` | float | Mean return on bearish calls (%) |
| `wf_coverage` | float | fired_n / total validation observations |
| `baseline_accuracy` | float | Majority-class baseline accuracy |
| `momentum_accuracy` | float | Horizon-matched momentum baseline accuracy |
| `dead_zone_pct` | float | Global dead-zone threshold applied to returns (%) |
| `n_train` | int | Samples retained after dead-zone filter |
| `lookahead` | int | Same as `lookahead_cycles` in `/api/signal` |
| `feature_weights` | object | `{bw_zscore, bw_zscore_lag1, reachable_zscore}` logistic regression weights |
| `rolling` | array | Per-snapshot `{snapshot_id, created_at, proba_up, price_usd, total_bandwidth, zscore}` |
| `event_study` | array | Forward BTC returns by Z-score bucket × horizon × min-persistence |

---

## Network State

### `GET /api/summary`

Latest aggregate network state.

```json
{
  "latest_snapshot": {
    "id": 142,
    "created_at": "2026-04-19T10:30:00Z",
    "source_node_host": "192.168.1.245",
    "node_count": 32,
    "reachable_count": 28,
    "avg_latency_ms": 84.3,
    "total_bytes_sent": 48200000,
    "total_bytes_recv": 91400000,
    "bw_delta_sent": 120000,
    "bw_delta_recv": 240000,
    "price_usd": 94250.0
  },
  "totals": {
    "total_nodes": 1842,
    "reachable_nodes": 1204
  },
  "top_countries": [
    { "country_iso": "US", "country_name": "United States", "node_count": 412 }
  ]
}
```

`bw_delta_sent` / `bw_delta_recv` are the per-cycle throughput values (bytes transferred
since the previous snapshot). These are the values that drive the bandwidth signal.
`total_bytes_sent` / `total_bytes_recv` are cumulative session counters preserved for
reference only.

---

### `GET /api/nodes`

All known peer records enriched with geo and ASN data.

Query params:
- `limit` — max records returned (default 500, min 1, max 5000)

```json
[
  {
    "address": "1.2.3.4",
    "port": 8333,
    "source": "rpc:getpeerinfo",
    "first_seen": "2026-04-18T08:00:00Z",
    "last_seen": "2026-04-19T10:30:00Z",
    "reachable": 1,
    "latency_ms": 42.1,
    "protocol_version": 70016,
    "user_agent": "/Satoshi:27.0.0/",
    "services": 1033,
    "block_height": 894201,
    "bytes_sent": 48200000,
    "bytes_recv": 91400000,
    "country_iso": "DE",
    "country_name": "Germany",
    "city_name": "Frankfurt",
    "latitude": 50.11,
    "longitude": 8.68,
    "asn": 24940,
    "asn_org": "Hetzner Online GmbH"
  }
]
```

---

### `GET /api/snapshots`

Recent collection cycles in reverse-chronological order.

Query params:
- `limit` — max cycles returned (default 50, min 1, max 500)

```json
[
  {
    "id": 142,
    "created_at": "2026-04-19T10:30:00Z",
    "node_count": 32,
    "reachable_count": 28,
    "avg_latency_ms": 84.3,
    "total_bytes_sent": 48200000,
    "total_bytes_recv": 91400000,
    "price_usd": 94250.0
  }
]
```

---

### `GET /api/bandwidth/history`

Bandwidth time series with moving averages, trend, and per-cycle throughput deltas.
This is the data series the ML model trains on.

Query params:
- `limit` — max snapshots returned (default 100, min 10, max 500)

```json
{
  "trend_direction": "up",
  "trend_pct": 3.4,
  "history": [
    {
      "id": 141,
      "created_at": "2026-04-19T10:20:00Z",
      "total_bytes_sent": 48080000,
      "total_bytes_recv": 91160000,
      "bw_delta_sent": 115000,
      "bw_delta_recv": 230000,
      "node_count": 31,
      "reachable_count": 27,
      "price_usd": 94100.0,
      "total_bandwidth": 345000,
      "ma5": 338000.0,
      "ma10": 321000.0
    }
  ]
}
```

| Field | Description |
|---|---|
| `trend_direction` | `"up"` \| `"down"` \| `"flat"` — linear regression slope over last 10 cycles |
| `trend_pct` | Slope as a percentage of mean bandwidth |
| `total_bandwidth` | `bw_delta_sent + bw_delta_recv` — per-cycle throughput in bytes |
| `ma5` | 5-cycle moving average of `total_bandwidth` |
| `ma10` | 10-cycle moving average of `total_bandwidth` |

---

### `GET /api/mempool/history`

Mempool time series for transaction-flow analysis. This becomes useful only after
the node leaves Initial Block Download. During IBD the collector skips mempool
snapshotting to avoid adding RPC load for non-representative data.

Query params:
- `limit` — max snapshots returned (default 100, min 10, max 500)

```json
{
  "history": [
    {
      "id": 142,
      "created_at": "2026-04-19T10:30:00Z",
      "mempool_tx_count": 3245,
      "mempool_bytes": 1884503.0,
      "mempool_usage_bytes": 7321120.0,
      "mempool_total_fee_btc": 0.1842,
      "mempool_unbroadcast_count": 3,
      "price_usd": 94250.0,
      "mempool_tx_delta": 112.0,
      "mempool_bytes_delta": 42117.0,
      "mempool_total_fee_delta_btc": 0.0061
    }
  ]
}
```

| Field | Description |
|---|---|
| `mempool_tx_count` | Transaction count from `getmempoolinfo.size` |
| `mempool_bytes` | Serialized transaction bytes in mempool |
| `mempool_usage_bytes` | Actual mempool memory usage |
| `mempool_total_fee_btc` | Aggregate fee value currently sitting in mempool |
| `mempool_unbroadcast_count` | Transactions not yet announced to peers |
| `mempool_tx_delta` | Change in mempool transaction count vs previous stored snapshot |
| `mempool_bytes_delta` | Change in mempool bytes vs previous stored snapshot |
| `mempool_total_fee_delta_btc` | Change in aggregate mempool fees vs previous stored snapshot |

---

### `GET /api/traffic/countries`

Current byte totals grouped by country (from RPC peers with traffic telemetry).

Query params:
- `limit` — max countries returned (default 20, min 1, max 200)

```json
[
  {
    "country_name": "United States",
    "bytes_sent": 12400000,
    "bytes_recv": 28900000,
    "node_count": 8
  }
]
```

---

### `GET /api/node`

Embedded Bitcoin Core status from the stack-local RPC endpoint.

```json
{
  "configured": true,
  "reachable": true,
  "chain": "main",
  "blocks": 0,
  "headers": 0,
  "verification_progress": 0.0000000007,
  "initial_block_download": true,
  "pruned": true,
  "prune_target_mib": 2048,
  "size_on_disk_bytes": 293,
  "connections": 4,
  "subversion": "/Satoshi:31.0.0/",
  "protocol_version": 70016,
  "local_services": "0000000000000c08",
  "traffic_in_bytes": 63649019,
  "traffic_out_bytes": 88986,
  "uptime_seconds": 42,
  "reachable_peers": 4,
  "mempool_tx_count": 0,
  "mempool_bytes": 0,
  "mempool_usage_bytes": 0,
  "mempool_total_fee_btc": 0.0,
  "mempool_unbroadcast_count": 0,
  "mempool_full_rbf": true,
  "mempool_max_bytes": 300000000,
  "mempool_min_fee_btc_kvb": 0.000001,
  "min_relay_fee_btc_kvb": 0.000001,
  "capabilities": {
    "network_observation_ready": true,
    "transaction_observation_ready": false,
    "historical_tx_lookup_ready": false,
    "price_proxy_ready": false,
    "mempool_available": true,
    "txindex_synced": false,
    "constraints": ["initial_block_download", "txindex_not_synced"],
    "notes": ["Node is still syncing. Mempool and chain-tip data are not representative."]
  }
}
```

| Field | Type | Description |
|---|---|---|
| `configured` | bool | `true` when `BITCOIN_RPC_URL` is set. |
| `reachable` | bool | `true` when the mapper can reach the RPC endpoint. |
| `chain` | str\|null | Chain name, usually `main`. |
| `blocks` | int\|null | Current validated block height. |
| `headers` | int\|null | Best-known header height. |
| `verification_progress` | float\|null | Sync progress from `getblockchaininfo`. |
| `initial_block_download` | bool\|null | `true` while the node is still syncing. |
| `pruned` | bool\|null | Whether Bitcoin Core is running in pruned mode. |
| `prune_target_mib` | int\|null | Raw block/undo prune target in MiB. |
| `size_on_disk_bytes` | int\|null | Bitcoin Core datadir size on disk. |
| `connections` | int\|null | Active peer connections. |
| `subversion` | str\|null | Bitcoin Core user agent string. |
| `protocol_version` | int\|null | P2P protocol version. |
| `local_services` | str\|null | Advertised service bits. |
| `traffic_in_bytes` | int\|null | Lifetime inbound traffic from `getnettotals`. |
| `traffic_out_bytes` | int\|null | Lifetime outbound traffic from `getnettotals`. |
| `uptime_seconds` | int\|null | Node uptime in seconds. |
| `reachable_peers` | int | Number of current peers reported by `getpeerinfo`. |
| `mempool_tx_count` | int\|null | Current mempool transaction count. |
| `mempool_bytes` | int\|null | Serialized transaction bytes in mempool. |
| `mempool_usage_bytes` | int\|null | Actual mempool memory footprint. |
| `mempool_total_fee_btc` | float\|null | Aggregate BTC fees currently in mempool. |
| `mempool_unbroadcast_count` | int\|null | Local transactions not yet broadcast to peers. |
| `mempool_full_rbf` | bool\|null | Whether full-RBF is enabled on the node. |
| `mempool_max_bytes` | int\|null | Bitcoin Core configured mempool ceiling. |
| `mempool_min_fee_btc_kvb` | float\|null | Current mempool admission floor from `getmempoolinfo`. |
| `min_relay_fee_btc_kvb` | float\|null | Minimum relay fee floor from Bitcoin Core. |
| `capabilities` | object | Readiness summary for bandwidth observation, live transaction observation, historical tx lookup, and price-proxy suitability. |

`capabilities.price_proxy_ready` is the field to watch for transaction-driven
price-discovery work. It stays `false` while the node is in IBD or when mempool
observation is unavailable. `historical_tx_lookup_ready` stays `false` until
`txindex` is enabled and fully synced.

---

### `GET /api/health`

Stack freshness and readiness summary used by the Docker healthcheck and the
dashboard banners.

```json
{
  "ok": true,
  "startup_grace": false,
  "uptime_seconds": 14420.7,
  "checks": [
    {
      "name": "snapshot",
      "ok": true,
      "age_seconds": 8.2,
      "threshold_seconds": 60,
      "detail": "Snapshot 8s old (<= 60s)"
    },
    {
      "name": "rpc",
      "ok": true,
      "age_seconds": 0.0,
      "threshold_seconds": 300,
      "detail": "Last RPC OK 0s ago (IBD mode)"
    },
    {
      "name": "block",
      "ok": true,
      "age_seconds": 164170480.3,
      "threshold_seconds": 2700,
      "detail": "IBD in progress — tip 45602h behind current time (expected)"
    }
  ],
  "advisories": [
    {
      "name": "node_sync",
      "severity": "warning",
      "title": "Node Syncing",
      "detail": "Initial Block Download is still in progress. Do not use transaction-derived signal or mempool state yet."
    }
  ]
}
```

| Field | Type | Description |
|---|---|---|
| `ok` | bool | Health verdict for automation. `false` means freshness checks failed. |
| `startup_grace` | bool | `true` only during the configured startup grace window. |
| `checks` | array | Hard freshness checks for snapshot age, RPC liveness, and chain-tip progress. |
| `advisories` | array | Non-fatal workflow warnings. These do not flip the container unhealthy. |

When the node is in Initial Block Download, `ok` can remain `true` while
`advisories` carries a `node_sync` warning. That is the expected state for a
healthy but not yet transaction-ready stack.

---

## Trading

### `GET /api/portfolio`

Current trading state including balances, all open trades, and aggregate unrealised P&L.

```json
{
  "configured": true,
  "paper_trade": true,
  "keys_present": false,
  "paper_balance_gbp": 100.0,
  "trade_quote_gbp": 10.0,
  "profit_target_pct": 1.5,
  "stop_loss_pct": 2.0,
  "max_hold_hours": 24,
  "min_signal_hold_minutes": 60,
  "signal_exit_min_net_pct": 0.0,
  "rotation_min_net_pct": 0.0,
  "max_open_trades": 3,
  "gbp_balance": 79.84,
  "btc_balance": 0.00038142,
  "position_count": 2,
  "positions": [
    {
      "id": 17,
      "opened_at": "2026-04-19T10:30:00Z",
      "entry_price": 56780.0,
      "quantity_btc": 0.000175,
      "quote_gbp": 10.0,
      "fee_open": 0.06,
      "paper_trade": true,
      "current_price_gbp": 57310.0,
      "unrealised_pnl_gbp": 0.08,
      "unrealised_pnl_pct": 0.8
    }
  ],
  "position": {
    "id": 17,
    "opened_at": "2026-04-19T10:30:00Z",
    "entry_price": 56780.0,
    "quantity_btc": 0.000175,
    "quote_gbp": 10.0,
    "fee_open": 0.06,
    "paper_trade": true,
    "current_price_gbp": 57310.0,
    "unrealised_pnl_gbp": 0.08,
    "unrealised_pnl_pct": 0.8
  },
  "total_unrealised_pnl_gbp": 0.13,
  "total_unrealised_pnl_pct": 0.65,
  "stats": {
    "total_trades": 12,
    "winning_trades": 8,
    "total_pnl_gbp": 1.42,
    "avg_pnl_pct": 1.1,
    "total_fees_gbp": 1.44,
    "win_rate": 0.667,
    "open_trades": 2,
    "open_quote_gbp": 20.0,
    "open_quantity_btc": 0.00038142
  }
}
```

Notes:
- `positions` contains every currently open trade, oldest first.
- `position` is kept as the most recent open trade for backward compatibility.
- `total_unrealised_pnl_*` is aggregated across all open trades using the latest BTC/GBP spot.
- `min_signal_hold_minutes` delays BEARISH signal-based de-risk until each trade has
  been open at least this long; stop-loss and max-hold exits are unaffected.
- `signal_exit_min_net_pct` is the BEARISH signal exit floor. Open trades below this net
  P&L are not closed by signal de-risk.
- `rotation_min_net_pct` is the minimum net P&L required for cap-rotation to close an
  open trade and make room for a fresh BULLISH entry.
- `max_open_trades` is the concurrent entry cap enforced by the trader.

### `GET /api/trades`

Recent trade history, newest first, including both open and closed trades.

Query params:
- `limit` — max records returned (default 50, min 1, max 500)

Each trade row includes entry provenance fields:
- `opened_snapshot_id`
- `opened_signal`
- `opened_signal_detail`
- `opened_proba_up`
- `opened_zscore`
- `opened_persistence`

These fields allow restart-safe snapshot deduplication and make it clear which
model state opened each trade.

---

## Operational

### `GET /api/status`

Collector process state.

```json
{
  "status": "ok",
  "snapshot_id": 142,
  "examined": 32,
  "reachable": 28,
  "rpc_configured": true,
  "traffic_telemetry_available": true
}
```

`status` values: `"idle"` (no cycles run yet) · `"running"` (cycle in progress) ·
`"ok"` (last cycle succeeded) · `"error"` (last cycle failed, `error` field present) ·
`"cached"` (serving pre-existing DB on startup before first new cycle)

---

### `POST /api/collect`

Trigger an immediate collection cycle outside the normal interval. Blocks until the
cycle completes. Returns the same shape as `/api/status`.

---

### `GET /metrics`

Prometheus metrics endpoint. Scraped by the bundled Prometheus instance.

Key metrics:

| Metric | Type | Description |
|---|---|---|
| `bitcoin_mapper_proba_up` | Gauge | P(up) from latest signal (0.5 when gated/untrained) |
| `bitcoin_mapper_bw_zscore` | Gauge | Bandwidth Z-score from latest cycle |
| `bitcoin_mapper_signal_active` | Gauge | 1 when a BULLISH or BEARISH signal is firing, 0 otherwise |
| `bitcoin_mapper_cycle_bytes_sent` | Gauge | Per-cycle bytes sent delta from latest cycle |
| `bitcoin_mapper_cycle_bytes_recv` | Gauge | Per-cycle bytes received delta from latest cycle |
| `bitcoin_mapper_cycle_nodes` | Gauge | Total nodes in the latest collection cycle |
| `bitcoin_mapper_cycle_reachable_nodes` | Gauge | Reachable nodes in the latest cycle |
| `bitcoin_mapper_cycle_avg_latency_ms` | Gauge | Average peer latency in the latest cycle |
| `bitcoin_mapper_last_snapshot_timestamp` | Gauge | Unix timestamp of the last completed cycle |
| `bitcoin_mapper_rpc_enabled` | Gauge | 1 if Bitcoin Core RPC is configured |
| `bitcoin_mapper_traffic_peers` | Gauge | Peer records with real traffic telemetry |
| `bitcoin_mapper_country_nodes{country}` | Gauge | Node count by country |
| `bitcoin_mapper_peer_bytes_sent{address,country}` | Gauge | Cumulative bytes sent per peer |
| `bitcoin_mapper_peer_bytes_recv{address,country}` | Gauge | Cumulative bytes received per peer |
| `bitcoin_mapper_country_bytes_sent{country}` | Gauge | Cumulative bytes sent per country |
| `bitcoin_mapper_country_bytes_recv{country}` | Gauge | Cumulative bytes received per country |

---

## Integration Examples

### Poll for a new signal (Python)

```python
import time
import requests

last_snapshot_id = None

while True:
    r = requests.get("http://localhost:8088/api/signal", timeout=5)
    data = r.json()

    if data["snapshot_id"] != last_snapshot_id:
        last_snapshot_id = data["snapshot_id"]

        if not data["gated"] and data["signal"] in ("BULLISH", "BEARISH"):
            print(
                f"[{data['snapshot_at']}] {data['signal']}  "
                f"P(up)={data['proba_up']:.1%}  "
                f"Z={data['zscore']:+.2f}  "
                f"persist={data['persistence']} bars"
            )

    time.sleep(30)
```

### Grafana alert on signal firing

```promql
bitcoin_mapper_signal_active == 1
```

### Grafana alert on bandwidth anomaly

```promql
bitcoin_mapper_bw_zscore > 2.0
```

### Grafana P(up) panel

```promql
bitcoin_mapper_proba_up
```

---

## Notes

- **Bandwidth signal basis:** `total_bandwidth` is per-cycle throughput (bytes transferred
  since the previous snapshot), not a cumulative counter. The ML model trains on these
  delta values. Historical rows written before this change will show `total_bandwidth = 0`
  and will age out of the rolling training window naturally.

- **RPC requirement:** Traffic telemetry (`bytes_sent`, `bytes_recv`, bandwidth signal)
  requires Bitcoin Core RPC. Without RPC, the geo map and peer inventory work but the
  bandwidth chart will be empty and the ML model will not train. See `NODE_ACTIONS.txt`
  for setup instructions.

- **No auth:** All endpoints are unauthenticated. Bind only to trusted networks.
  The default Docker Compose exposes port 8088 on all interfaces — restrict this in
  production with a reverse proxy or firewall rule.
