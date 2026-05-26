"""Collection loop for Bitcoin network discovery."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from threading import Lock
import time
import urllib.error
import urllib.request

from prometheus_client import Gauge

from app.bitcoin_p2p import NodeTarget, ProbeResult, dedupe_targets, probe_node, resolve_dns_seed
from app.health import HealthReport, compute_health
from app.logging_utils import configure_logging
from app.maxmind_geo import MaxMindEnricher
from app.predictor import PredictionResult, run_prediction
from app.settings import Settings
from app.store import MapperStore


LOGGER_NAME = "bitcoin_network_mapper.collector"

METRIC_LAST_SNAPSHOT = Gauge(
    "bitcoin_mapper_last_snapshot_timestamp",
    "Unix timestamp of the latest completed collection cycle.",
)
METRIC_CYCLE_NODES = Gauge(
    "bitcoin_mapper_cycle_nodes",
    "Total nodes examined in the latest collection cycle.",
)
METRIC_CYCLE_REACHABLE = Gauge(
    "bitcoin_mapper_cycle_reachable_nodes",
    "Reachable nodes observed in the latest collection cycle.",
)
METRIC_CYCLE_AVG_LATENCY = Gauge(
    "bitcoin_mapper_cycle_avg_latency_ms",
    "Average connect latency in milliseconds for the latest cycle.",
)
METRIC_COUNTRY_NODES = Gauge(
    "bitcoin_mapper_country_nodes",
    "Node counts by country from the latest cycle.",
    ["country"],
)
METRIC_CYCLE_BYTES_SENT = Gauge(
    "bitcoin_mapper_cycle_bytes_sent",
    "Total bytes sent reported by RPC peers in the latest cycle.",
)
METRIC_CYCLE_BYTES_RECV = Gauge(
    "bitcoin_mapper_cycle_bytes_recv",
    "Total bytes received reported by RPC peers in the latest cycle.",
)
METRIC_PEER_BYTES_SENT = Gauge(
    "bitcoin_mapper_peer_bytes_sent",
    "Bytes sent to a peer reported by Bitcoin Core RPC.",
    ["address", "country"],
)
METRIC_PEER_BYTES_RECV = Gauge(
    "bitcoin_mapper_peer_bytes_recv",
    "Bytes received from a peer reported by Bitcoin Core RPC.",
    ["address", "country"],
)
METRIC_COUNTRY_BYTES_SENT = Gauge(
    "bitcoin_mapper_country_bytes_sent",
    "Bytes sent to peers grouped by country.",
    ["country"],
)
METRIC_COUNTRY_BYTES_RECV = Gauge(
    "bitcoin_mapper_country_bytes_recv",
    "Bytes received from peers grouped by country.",
    ["country"],
)
METRIC_RPC_ENABLED = Gauge(
    "bitcoin_mapper_rpc_enabled",
    "Whether Bitcoin Core RPC traffic collection is configured.",
)
METRIC_TRAFFIC_PEERS = Gauge(
    "bitcoin_mapper_traffic_peers",
    "Current peer records with real traffic telemetry.",
)
METRIC_PROBA_UP = Gauge(
    "bitcoin_mapper_proba_up",
    "ML model probability that BTC price will be higher in LOOKAHEAD cycles (0.5 = gated/untrained).",
)
METRIC_BW_ZSCORE = Gauge(
    "bitcoin_mapper_bw_zscore",
    "Bandwidth Z-score vs 20-cycle rolling baseline (anomaly signal).",
)
METRIC_SIGNAL_ACTIVE = Gauge(
    "bitcoin_mapper_signal_active",
    "1 = signal fired (BULLISH or BEARISH), 0 = gated or NEUTRAL.",
)


def assess_node_capabilities(
    blockchain: dict[str, object],
    network: dict[str, object],
    mempool: dict[str, object] | None,
    index_info: dict[str, object] | None,
) -> dict[str, object]:
    """Classify what the current node can support operationally."""
    constraints: list[str] = []
    notes: list[str] = []

    ibd = bool(blockchain.get("initialblockdownload"))
    connections = network.get("connections")
    connection_count = int(connections) if isinstance(connections, int) else 0
    mempool_available = isinstance(mempool, dict)
    tx_count = mempool.get("size") if mempool_available else None

    txindex_synced = False
    if isinstance(index_info, dict):
        txindex_info = index_info.get("txindex")
        if isinstance(txindex_info, dict):
            txindex_synced = bool(txindex_info.get("synced"))

    if ibd:
        constraints.append("initial_block_download")
        notes.append("Node is still syncing. Mempool and chain-tip data are not representative.")
    if connection_count <= 0:
        constraints.append("no_peer_connections")
    if not mempool_available:
        constraints.append("mempool_rpc_unavailable")
    if not txindex_synced:
        constraints.append("txindex_not_synced")

    network_observation_ready = connection_count > 0
    transaction_observation_ready = (not ibd) and connection_count > 0 and mempool_available
    historical_tx_lookup_ready = txindex_synced
    price_proxy_ready = transaction_observation_ready and isinstance(tx_count, int)

    if transaction_observation_ready and not historical_tx_lookup_ready:
        notes.append(
            "Live transaction observation is available, but historical transaction lookup is limited "
            "without a synced txindex."
        )
    if price_proxy_ready:
        notes.append(
            "Node is ready for mempool-derived transaction features. Current model still uses bandwidth only."
        )

    return {
        "network_observation_ready": network_observation_ready,
        "transaction_observation_ready": transaction_observation_ready,
        "historical_tx_lookup_ready": historical_tx_lookup_ready,
        "price_proxy_ready": price_proxy_ready,
        "mempool_available": mempool_available,
        "txindex_synced": txindex_synced,
        "constraints": constraints,
        "notes": notes,
    }


def _merge_rpc_and_p2p(results: list[ProbeResult]) -> list[ProbeResult]:
    """Merge duplicate (host, port) entries, combining RPC bandwidth with P2P handshake data."""
    ordered: dict[tuple[str, int], ProbeResult] = {}
    for r in results:
        key = (r.host, r.port)
        if key not in ordered:
            ordered[key] = r
            continue
        existing = ordered[key]
        is_rpc = r.source.startswith("rpc:")
        rpc_r = r if is_rpc else existing
        p2p_r = existing if is_rpc else r
        merged = ProbeResult(
            host=rpc_r.host,
            port=rpc_r.port,
            source=rpc_r.source,
            depth=rpc_r.depth,
            reachable=p2p_r.reachable or rpc_r.reachable,
            latency_ms=p2p_r.latency_ms if p2p_r.latency_ms is not None else rpc_r.latency_ms,
            protocol_version=p2p_r.protocol_version or rpc_r.protocol_version,
            user_agent=p2p_r.user_agent or rpc_r.user_agent,
            services=p2p_r.services or rpc_r.services,
            block_height=p2p_r.block_height or rpc_r.block_height,
            bytes_sent=rpc_r.bytes_sent,
            bytes_recv=rpc_r.bytes_recv,
            error=p2p_r.error if p2p_r.error and not rpc_r.error else rpc_r.error,
            discovered=p2p_r.discovered or rpc_r.discovered,
        )
        merged.enrichment = (
            getattr(p2p_r, "enrichment", None) or getattr(rpc_r, "enrichment", None) or {}
        )
        ordered[key] = merged
    return list(ordered.values())


class BitcoinNetworkCollector:
    """Collect Bitcoin node metadata into the mapper store."""

    def __init__(self, settings: Settings) -> None:
        """Prepare the collector with runtime settings."""
        self.settings = settings
        self.logger = logging.getLogger(LOGGER_NAME)
        self.store = MapperStore(settings.storage_path)
        self.enricher = MaxMindEnricher(settings.maxmind_db_root)
        self._lock = Lock()
        self.startup_ts: float = time.time()
        self.last_rpc_ok_ts: float | None = None
        self.last_block_mediantime: int | None = None
        self.last_block_ibd: bool | None = None
        summary = self.store.summary()
        latest_snapshot = summary.get("latest_snapshot")
        if latest_snapshot:
            self.latest_cycle = {"status": "cached", "summary": summary}
        else:
            self.latest_cycle = {"status": "idle"}
        self.latest_signal: dict[str, object] = {}
        self.latest_prediction: dict[str, object] = {}
        self._update_metrics(summary)
        self._warm_prediction_cache(summary)

    def _rpc_request(
        self, method: str, params: list[object] | None = None
    ) -> urllib.request.Request:
        request = urllib.request.Request(
            self.settings.bitcoin_rpc_url or "",
            headers={"Content-Type": "application/json"},
            data=json.dumps(
                {
                    "jsonrpc": "1.0",
                    "id": "bitcoin-network-mapper",
                    "method": method,
                    "params": params or [],
                }
            ).encode("utf-8"),
        )
        if self.settings.bitcoin_rpc_user and self.settings.bitcoin_rpc_password:
            token = f"{self.settings.bitcoin_rpc_user}:{self.settings.bitcoin_rpc_password}".encode(
                "utf-8"
            )
            import base64

            request.add_header("Authorization", f"Basic {base64.b64encode(token).decode('ascii')}")
        return request

    def _rpc_call(self, method: str, params: list[object] | None = None) -> object | None:
        if not self.settings.bitcoin_rpc_url:
            return None
        request = self._rpc_request(method, params=params)
        try:
            with urllib.request.urlopen(
                request, timeout=self.settings.request_timeout_seconds
            ) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
            self.logger.warning("RPC call failed method=%s error=%s", method, exc)
            return None
        self.last_rpc_ok_ts = time.time()
        result = payload.get("result")
        if method == "getblockchaininfo" and isinstance(result, dict):
            mediantime = result.get("mediantime")
            if isinstance(mediantime, (int, float)):
                self.last_block_mediantime = int(mediantime)
            ibd = result.get("initialblockdownload")
            if isinstance(ibd, bool):
                self.last_block_ibd = ibd
        return result

    def _bootstrap_targets(self) -> list[NodeTarget]:
        targets: list[NodeTarget] = [
            NodeTarget(
                host=self.settings.bitcoin_node_host,
                port=self.settings.bitcoin_node_port,
                source="local-node",
                depth=0,
            )
        ]
        for seed in self.settings.bootstrap_seeds:
            targets.extend(resolve_dns_seed(seed, self.settings.bitcoin_node_port))
        return dedupe_targets(targets)

    def _fetch_price(self) -> float | None:
        """Return current BTC/USD spot price from Binance public API."""
        try:
            req = urllib.request.Request(
                "https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT",
                headers={"User-Agent": "bitcoin-network-mapper/1.0"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return float(data["price"])
        except Exception:  # noqa: BLE001
            return None

    def _probe_rpc(self) -> list[ProbeResult]:
        peers = self._rpc_call("getpeerinfo")
        if not isinstance(peers, list):
            return []
        results: list[ProbeResult] = []
        for peer in peers:
            address = str(peer.get("addr", "")).rsplit(":", maxsplit=1)
            if len(address) != 2:
                continue
            host, port_text = address
            try:
                port = int(port_text)
            except ValueError:
                continue
            results.append(
                ProbeResult(
                    host=host.strip("[]"),
                    port=port,
                    source="rpc:getpeerinfo",
                    depth=0,
                    reachable=True,
                    latency_ms=float(peer.get("pingtime", 0.0) * 1000.0),
                    protocol_version=peer.get("version"),
                    user_agent=peer.get("subver"),
                    services=int(peer.get("services", "0x0"), 16)
                    if isinstance(peer.get("services"), str)
                    else None,
                    block_height=peer.get("startingheight"),
                    bytes_sent=float(peer.get("bytessent", 0.0) or 0.0),
                    bytes_recv=float(peer.get("bytesrecv", 0.0) or 0.0),
                )
            )
        return results

    def _probe_mempool(self) -> dict[str, object] | None:
        """Return mempool summary from Bitcoin Core RPC when available."""
        if self.last_block_ibd is True:
            return None
        mempool = self._rpc_call("getmempoolinfo")
        if not isinstance(mempool, dict):
            return None
        return {
            "tx_count": mempool.get("size"),
            "bytes": mempool.get("bytes"),
            "usage_bytes": mempool.get("usage"),
            "total_fee_btc": mempool.get("total_fee"),
            "unbroadcast_count": mempool.get("unbroadcastcount"),
            "full_rbf": mempool.get("fullrbf"),
            "max_mempool_bytes": mempool.get("maxmempool"),
            "mempool_min_fee_btc_kvb": mempool.get("mempoolminfee"),
            "min_relay_fee_btc_kvb": mempool.get("minrelaytxfee"),
        }

    def node_status(self) -> dict[str, object]:
        """Return current local-node RPC telemetry for the dashboard."""
        if not self.settings.bitcoin_rpc_url:
            return {
                "configured": False,
                "reachable": False,
                "managed": self.settings.embedded_bitcoind_enabled,
                "node_host": self.settings.bitcoin_node_host,
            }

        blockchain = self._rpc_call("getblockchaininfo")
        network = self._rpc_call("getnetworkinfo")
        net_totals = self._rpc_call("getnettotals")
        mempool = self._rpc_call("getmempoolinfo")
        index_info = self._rpc_call("getindexinfo")
        uptime = self._rpc_call("uptime")
        peers = self._rpc_call("getpeerinfo")

        reachable = isinstance(blockchain, dict) and isinstance(network, dict)
        if not reachable:
            return {
                "configured": True,
                "reachable": False,
                "managed": self.settings.embedded_bitcoind_enabled,
                "node_host": self.settings.bitcoin_node_host,
            }

        blockchain = blockchain if isinstance(blockchain, dict) else {}
        network = network if isinstance(network, dict) else {}
        net_totals = net_totals if isinstance(net_totals, dict) else {}
        mempool = mempool if isinstance(mempool, dict) else None
        index_info = index_info if isinstance(index_info, dict) else None
        peer_records = peers if isinstance(peers, list) else []
        capabilities = assess_node_capabilities(blockchain, network, mempool, index_info)

        prune_target_mib: int | None = None
        prune_target = blockchain.get("prune_target_size")
        if isinstance(prune_target, (int, float)) and prune_target > 0:
            prune_target_mib = int(prune_target / (1024 * 1024))

        return {
            "configured": True,
            "reachable": True,
            "managed": self.settings.embedded_bitcoind_enabled,
            "node_host": self.settings.bitcoin_node_host,
            "chain": blockchain.get("chain"),
            "blocks": blockchain.get("blocks"),
            "headers": blockchain.get("headers"),
            "verification_progress": blockchain.get("verificationprogress"),
            "initial_block_download": blockchain.get("initialblockdownload"),
            "pruned": blockchain.get("pruned", False),
            "prune_target_mib": prune_target_mib,
            "size_on_disk_bytes": blockchain.get("size_on_disk"),
            "connections": network.get("connections"),
            "subversion": network.get("subversion"),
            "protocol_version": network.get("protocolversion"),
            "local_services": network.get("localservices"),
            "traffic_in_bytes": net_totals.get("totalbytesrecv"),
            "traffic_out_bytes": net_totals.get("totalbytessent"),
            "uptime_seconds": uptime if isinstance(uptime, int) else None,
            "reachable_peers": len(peer_records),
            "mempool_tx_count": mempool.get("size") if mempool else None,
            "mempool_bytes": mempool.get("bytes") if mempool else None,
            "mempool_usage_bytes": mempool.get("usage") if mempool else None,
            "mempool_total_fee_btc": mempool.get("total_fee") if mempool else None,
            "mempool_unbroadcast_count": mempool.get("unbroadcastcount") if mempool else None,
            "mempool_full_rbf": mempool.get("fullrbf") if mempool else None,
            "mempool_max_bytes": mempool.get("maxmempool") if mempool else None,
            "mempool_min_fee_btc_kvb": mempool.get("mempoolminfee") if mempool else None,
            "min_relay_fee_btc_kvb": mempool.get("minrelaytxfee") if mempool else None,
            "capabilities": capabilities,
        }

    def health(self) -> HealthReport:
        """Return a live health report for the stack.

        Performs a single lightweight RPC call (``getblockchaininfo``) so the
        report reflects the current state of bitcoind, not just cached
        timestamps. Subsequent fields come from the collector's own tracked
        timestamps and the snapshot store.
        """
        self._rpc_call("getblockchaininfo")
        snapshot = self.store.summary().get("latest_snapshot") or {}
        last_snapshot_iso = snapshot.get("created_at") if isinstance(snapshot, dict) else None
        return compute_health(
            now_ts=time.time(),
            startup_ts=self.startup_ts,
            last_snapshot_at_iso=last_snapshot_iso if isinstance(last_snapshot_iso, str) else None,
            last_rpc_ok_ts=self.last_rpc_ok_ts,
            last_block_time_ts=self.last_block_mediantime,
            collection_interval_seconds=self.settings.collection_interval_seconds,
            ibd=self.last_block_ibd,
        )

    def collect_once(self) -> dict[str, object]:
        """Run a single collection cycle and return summary metadata."""
        with self._lock:
            self.latest_cycle = {"status": "running"}
            self.logger.info(
                "Starting collection cycle host=%s max_nodes=%s depth=%s timeout=%ss",
                self.settings.bitcoin_node_host,
                self.settings.max_nodes_per_cycle,
                self.settings.crawl_depth,
                self.settings.request_timeout_seconds,
            )
            queue = deque((target, target.depth) for target in self._bootstrap_targets())
            seen: set[tuple[str, int]] = set()
            results: list[ProbeResult] = self._probe_rpc()
            for rpc_result in results:
                key = (rpc_result.host, rpc_result.port)
                if key not in seen:
                    queue.appendleft(
                        (
                            NodeTarget(
                                host=rpc_result.host,
                                port=rpc_result.port,
                                source="rpc-seeded-probe",
                                depth=0,
                            ),
                            0,
                        )
                    )

            while queue and len(results) < self.settings.max_nodes_per_cycle:
                target, depth = queue.popleft()
                key = (target.host, target.port)
                if key in seen:
                    continue
                seen.add(key)
                request_addr = depth < self.settings.crawl_depth
                result = probe_node(
                    target,
                    timeout_seconds=self.settings.request_timeout_seconds,
                    request_addr=request_addr,
                )
                result.enrichment = self.enricher.lookup(result.host)
                results.append(result)
                if request_addr and result.discovered:
                    for discovered in result.discovered:
                        if (discovered.host, discovered.port) in seen:
                            continue
                        queue.append((discovered, discovered.depth))

            results = _merge_rpc_and_p2p(results)
            price_usd = self._fetch_price()
            mempool = self._probe_mempool()
            snapshot_id = self.store.write_snapshot(
                self.settings.bitcoin_node_host,
                results,
                price_usd=price_usd,
                mempool=mempool,
            )
            summary = self.store.summary()
            self._update_metrics(summary)
            self._update_prediction_cache(snapshot_id, summary)
            self.latest_cycle = {
                "status": "ok",
                "snapshot_id": snapshot_id,
                "examined": len(results),
                "reachable": sum(1 for result in results if result.reachable),
                "summary": summary,
            }
            self.logger.info(
                "Completed collection cycle snapshot=%s examined=%s reachable=%s",
                snapshot_id,
                self.latest_cycle["examined"],
                self.latest_cycle["reachable"],
            )
            return self.latest_cycle

    def _warm_prediction_cache(self, summary: dict[str, object]) -> None:
        """Populate cached prediction state from persisted history at startup."""
        snapshot = summary.get("latest_snapshot") or {}
        snapshot_id = snapshot.get("id")
        if not isinstance(snapshot_id, int):
            return
        try:
            self._update_prediction_cache(snapshot_id, summary)
        except Exception:  # noqa: BLE001
            self.logger.exception("Prediction cache warmup failed for snapshot=%s", snapshot_id)

    def _update_metrics(self, summary: dict[str, object]) -> None:
        snapshot = summary.get("latest_snapshot") or {}
        totals = summary.get("totals") or {}
        countries = summary.get("top_countries") or []
        traffic_by_country = self.store.latest_traffic_by_country()
        latest_nodes = self.store.latest_nodes_with_traffic(limit=2000)
        snapshot_created_at = snapshot.get("created_at") if isinstance(snapshot, dict) else None
        snapshot_ts = self._snapshot_timestamp(snapshot_created_at)
        if snapshot_ts is not None:
            METRIC_LAST_SNAPSHOT.set(snapshot_ts)
        else:
            METRIC_LAST_SNAPSHOT.set_to_current_time()
        METRIC_CYCLE_NODES.set(float(totals.get("total_nodes") or 0))
        METRIC_CYCLE_REACHABLE.set(float(totals.get("reachable_nodes") or 0))
        METRIC_CYCLE_AVG_LATENCY.set(float(snapshot.get("avg_latency_ms") or 0.0))
        METRIC_CYCLE_BYTES_SENT.set(float(snapshot.get("bw_delta_sent") or 0.0))
        METRIC_CYCLE_BYTES_RECV.set(float(snapshot.get("bw_delta_recv") or 0.0))
        METRIC_RPC_ENABLED.set(1.0 if self.settings.bitcoin_rpc_url else 0.0)
        METRIC_TRAFFIC_PEERS.set(float(len(latest_nodes)))
        METRIC_COUNTRY_NODES.clear()
        METRIC_PEER_BYTES_SENT.clear()
        METRIC_PEER_BYTES_RECV.clear()
        METRIC_COUNTRY_BYTES_SENT.clear()
        METRIC_COUNTRY_BYTES_RECV.clear()
        for country in countries:
            METRIC_COUNTRY_NODES.labels(country=country["country_name"]).set(
                float(country["node_count"])
            )
        for node in latest_nodes:
            country_name = node.get("country_name") or "Unknown"
            address = f"{node['address']}:{node['port']}"
            METRIC_PEER_BYTES_SENT.labels(address=address, country=country_name).set(
                float(node.get("bytes_sent") or 0.0)
            )
            METRIC_PEER_BYTES_RECV.labels(address=address, country=country_name).set(
                float(node.get("bytes_recv") or 0.0)
            )
        for country in traffic_by_country:
            METRIC_COUNTRY_BYTES_SENT.labels(country=country["country_name"]).set(
                float(country.get("bytes_sent") or 0.0)
            )
            METRIC_COUNTRY_BYTES_RECV.labels(country=country["country_name"]).set(
                float(country.get("bytes_recv") or 0.0)
            )

    def _snapshot_timestamp(self, created_at: object) -> float | None:
        """Return a Unix timestamp for a snapshot ISO timestamp, or None."""
        if not isinstance(created_at, str) or not created_at:
            return None
        try:
            return (
                datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                .astimezone(timezone.utc)
                .timestamp()
            )
        except ValueError:
            return None

    def _build_prediction_payload(
        self,
        snapshot_id: int,
        summary: dict[str, object],
        result: PredictionResult,
    ) -> tuple[dict[str, object], dict[str, object]]:
        """Return cached full prediction and lightweight signal payloads."""
        snap = summary.get("latest_snapshot") or {}
        snapshot_at = snap.get("created_at") or ""
        lookahead_seconds = result.lookahead * self.settings.collection_interval_seconds
        signal_short = result.signal_short if result.trained else "WAIT"

        prediction_payload = {
            "trained": result.trained,
            "proba_up": result.proba_up,
            "signal": result.signal,
            "signal_short": signal_short,
            "gated": result.gated,
            "persistence": result.persistence,
            "wf_accuracy_mean": result.wf_accuracy_mean,
            "wf_accuracy_std": result.wf_accuracy_std,
            "wf_brier_mean": result.wf_brier_mean,
            "wf_fired_n": result.wf_fired_n,
            "wf_fired_prec": result.wf_fired_prec,
            "wf_fired_ret_pct": result.wf_fired_ret_pct,
            "wf_fired_med_pct": result.wf_fired_med_pct,
            "wf_fired_worst": result.wf_fired_worst,
            "wf_bull_ret_pct": result.wf_bull_ret_pct,
            "wf_bear_ret_pct": result.wf_bear_ret_pct,
            "wf_coverage": result.wf_coverage,
            "baseline_accuracy": result.baseline_accuracy,
            "momentum_accuracy": result.momentum_accuracy,
            "dead_zone_pct": result.dead_zone_pct,
            "n_samples": result.n_samples,
            "n_train": result.n_train,
            "zscore": result.zscore,
            "lookahead": result.lookahead,
            "feature_weights": result.feature_weights,
            "rolling": result.rolling,
            "event_study": result.event_study,
            "message": result.message,
        }

        signal_payload = {
            "snapshot_id": snapshot_id,
            "snapshot_at": snapshot_at,
            "trained": result.trained,
            "gated": result.gated,
            "signal": signal_short,
            "signal_detail": result.signal,
            "proba_up": result.proba_up,
            "zscore": result.zscore,
            "persistence": result.persistence,
            "anomaly": abs(result.zscore) >= 1.5,
            "lookahead_cycles": result.lookahead,
            "lookahead_seconds": lookahead_seconds,
            "wf_accuracy": result.wf_accuracy_mean,
            "wf_fired_precision": result.wf_fired_prec,
            "wf_fired_mean_return_pct": result.wf_fired_ret_pct,
            "n_samples": result.n_samples,
            "message": result.message,
        }
        return prediction_payload, signal_payload

    def _update_prediction_cache(self, snapshot_id: int, summary: dict[str, object]) -> None:
        """Run prediction once per cycle and cache both detailed and lightweight payloads."""
        snap = summary.get("latest_snapshot") or {}
        try:
            bw_data = self.store.bandwidth_history(limit=200)
            result = run_prediction(bw_data["history"])
        except Exception:  # noqa: BLE001
            self.logger.exception("Signal computation failed for snapshot=%s", snapshot_id)
            return

        prediction_payload, signal_payload = self._build_prediction_payload(
            snapshot_id, summary, result
        )
        signal_short = signal_payload["signal"]
        signal_active = (
            result.trained and not result.gated and signal_short in ("BULLISH", "BEARISH")
        )

        self.latest_prediction = prediction_payload
        self.latest_signal = signal_payload

        METRIC_PROBA_UP.set(result.proba_up)
        METRIC_BW_ZSCORE.set(result.zscore)
        METRIC_SIGNAL_ACTIVE.set(1.0 if signal_active else 0.0)

        self.logger.info(
            "Signal updated snapshot=%s signal=%s proba_up=%.3f zscore=%+.2f gated=%s",
            snapshot_id,
            signal_short,
            result.proba_up,
            result.zscore,
            result.gated,
        )


def build_collector(settings: Settings) -> BitcoinNetworkCollector:
    """Return a configured collector instance."""
    configure_logging(settings, LOGGER_NAME)
    settings.storage_path.parent.mkdir(parents=True, exist_ok=True)
    Path(settings.maxmind_db_root).mkdir(parents=True, exist_ok=True)
    return BitcoinNetworkCollector(settings)
