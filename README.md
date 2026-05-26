# Bitcoin Network Mapper

[![CI](https://github.com/tg12/bitcoin-network-mapper/actions/workflows/ci.yml/badge.svg)](https://github.com/tg12/bitcoin-network-mapper/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Bitcoin Network Mapper is an experimental stack that crawls the Bitcoin P2P
network, enriches peers with MaxMind geography and ASN data, stores snapshots in
SQLite, and tries to use bandwidth anomalies as a proxy for short-horizon BTC
price direction.

This repository is being released because the core thesis did not hold up well
enough to justify continued private development. The code is still useful as a
reference implementation for:

- Bitcoin P2P peer discovery and light probing
- Bitcoin Core RPC bandwidth collection
- network telemetry storage and API serving
- a full Docker-based experiment harness for testing alternative signals

If someone else can extract a better signal from the same data, this code should
save them time.

The longer release note is in [docs/FAILED_THESIS.md](docs/FAILED_THESIS.md).

## Related links

- JS Labs: <https://labs.jamessawyer.co.uk/>
- James Sawyer: <https://www.jamessawyer.co.uk/>
- CVE PoC Search: <https://labs.jamessawyer.co.uk/cves/>

## Project status

Status: archived experiment, released as-is for research and reuse.

What failed:

- The original thesis was that unusual peer traffic and bandwidth spikes could
  act as an early warning signal for BTC price moves.
- In practice, the signal was too noisy, too indirect, and too easy to confuse
  with node-level and network-level operational effects.
- The project reached "interesting instrumentation" but not "reliable trading
  edge".

What still may be useful:

- peer churn and peer reachability studies
- mempool and network health instrumentation
- geographic and ASN concentration analysis
- testing different event-study or market-regime ideas on top of node telemetry

## What it does

The stack combines:

- `bitcoind` in pruned mode for RPC access and peer telemetry
- a Python collector that:
  - reads `getpeerinfo`
  - performs P2P handshake and `getaddr` discovery
  - enriches peers with MaxMind city and ASN data
  - records snapshots, nodes, observations, and trades in SQLite
- a FastAPI server for summaries, node data, bandwidth history, health, and
  prediction endpoints
- a small frontend dashboard
- Prometheus and Grafana for metrics
- an optional Coinbase trading layer, with paper trading enabled by default

The prediction path uses simple engineered features around bandwidth deltas and
z-scores. It is transparent by design and intended for experimentation, not as a
production trading system.

## Architecture

```text
bitcoind (RPC + outbound peer telemetry)
        |
        v
collector.py -> bitcoin_p2p.py -> maxmind_geo.py
        |
        v
store.py (SQLite)
        |
        +-> server.py (FastAPI API + frontend)
        +-> predictor.py (bandwidth anomaly model)
        +-> trader.py (optional paper/live execution)

Prometheus -> Grafana
```

## Quick start

Requirements:

- Docker with Compose
- Python 3.11+ for local test runs
- optional MaxMind account for automatic GeoLite refresh
- optional Coinbase API credentials for live trading

Run locally:

```sh
cp .env.example .env
./stack.sh up
./stack.sh collect
./stack.sh logs -f mapper
```

Default local URLs:

- dashboard: `http://localhost:8088`
- grafana: `http://localhost:3001`
- prometheus: `http://localhost:9091`

To run tests:

```sh
python3 -m pytest -q
```

## Main endpoints

- `GET /api/summary`
- `GET /api/nodes`
- `GET /api/snapshots`
- `GET /api/bandwidth/history`
- `GET /api/mempool/history`
- `GET /api/prediction`
- `GET /api/signal`
- `GET /api/node`
- `GET /api/portfolio`
- `GET /api/trades`
- `GET /api/health`
- `GET /metrics`

The fuller API reference is in [API.md](API.md).

## Configuration

The main runtime configuration lives in `.env`. Start from
[`.env.example`](.env.example) and adjust:

- Bitcoin RPC and node host settings
- collection interval and crawl depth
- MaxMind credentials
- paper-trading or live-trading settings
- local ports and log level

Important defaults:

- `PAPER_TRADE=true`
- `COLLECTION_INTERVAL_SECONDS=600`
- `MAX_NODES_PER_CYCLE=32`
- `PROFIT_TARGET_PCT=1.5`
- `STOP_LOSS_PCT=2.0`
- `MAX_HOLD_HOURS=24`

## Repo hygiene for public release

Runtime state is intentionally not part of the repository:

- `.env`
- `data/`
- `maxmind_databases/`
- `backups/`
- SQLite files and logs

That keeps the repo rebuildable on a fresh machine and avoids leaking local
operational state.

## Limitations

- The signal quality is not good enough to claim predictive edge.
- A lot of measured traffic is shaped by your own node topology, peer mix,
  sync state, and uptime.
- Embedded live trading code increases review burden. Keep `PAPER_TRADE=true`
  unless you have audited the execution path yourself.
- MaxMind enrichment depends on local database availability and licence terms.
- Docker Compose includes an autoheal sidecar that mounts the Docker socket. Do
  not treat this as a hardened deployment.

## Why release it anyway

Negative results are still useful when the code is reproducible.

This repository is meant to provide:

- a worked example of collecting Bitcoin network telemetry
- an end-to-end environment for testing alternative signals
- a baseline that others can simplify, fork, or repurpose

If you use this code, the most promising next step is probably not tuning the
existing model harder. It is choosing a better target or a better network-derived
feature set.

## Suggested follow-up ideas

- replace raw bandwidth focus with peer churn, connection age, or addr entropy
- study mempool transitions relative to volatility regimes
- compare ASN concentration changes against exchange or regional news events
- treat this as an event-study framework instead of a direct predictor
- strip out the trading layer and use the stack only for measurement

## Safety

Nothing in this repository is financial advice. The trading logic exists to test
an experiment end to end. Assume it can lose money.

## Support

If this repository was useful and you want to support further experiments,
Bitcoin donations are welcome:

- BTC: `36Hs6atY4XDwS8AK6qcSLtyVLCqX85fm1w`

## Additional docs

- [API.md](API.md)
- [UPGRADING.md](UPGRADING.md)
- [docs/FAILED_THESIS.md](docs/FAILED_THESIS.md)
- [CONTRIBUTING.md](CONTRIBUTING.md)
- [SECURITY.md](SECURITY.md)
