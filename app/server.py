"""FastAPI server for the Bitcoin network mapper."""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from pathlib import Path
import threading
import time

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
import uvicorn

from app.coinbase_client import CoinbaseClient, get_spot_price_gbp
from app.collector import BitcoinNetworkCollector, build_collector
from app.logging_utils import configure_logging
from app.predictor import run_prediction
from app.settings import Settings, load_settings
from app.trader import (
    ROTATION_MIN_NET_PCT,
    SIGNAL_EXIT_MIN_NET_PCT,
    Trader,
    build_trader,
)


BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
STATIC_DIR = FRONTEND_DIR / "static"

logger = logging.getLogger("bitcoin_network_mapper.server")
settings = load_settings()
collector = build_collector(settings)
stop_event = threading.Event()


def _asset_version(path: Path) -> str:
    """Return a stable cache-busting token derived from file mtime."""
    return str(int(path.stat().st_mtime))


def _render_index_html() -> str:
    """Render the dashboard shell with current asset versions."""
    html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    return html.replace("__APP_CSS_V__", _asset_version(STATIC_DIR / "app.css")).replace(
        "__APP_JS_V__", _asset_version(STATIC_DIR / "app.js")
    )


# ── Spot price cache (shared across endpoints) ────────────────────────────────
_SPOT_TTL_S = 15.0  # seconds between Coinbase public API calls
_spot_price: float | None = None
_spot_ts: float = 0.0
_spot_lock = threading.Lock()


def _get_spot_cached() -> float | None:
    """Return BTC-GBP spot price, refreshing at most every _SPOT_TTL_S seconds."""
    global _spot_price, _spot_ts
    now = time.monotonic()
    with _spot_lock:
        if now - _spot_ts >= _SPOT_TTL_S:
            p = get_spot_price_gbp()
            if p is not None:
                _spot_price = p
                _spot_ts = now
        return _spot_price


# ── Optional trader ───────────────────────────────────────────────────────────
# Paper mode: works without any Coinbase keys — uses a virtual GBP balance.
# Live mode:  requires COINBASE_API_KEY_NAME + COINBASE_API_KEY_SECRET.

trader: Trader | None = None


def _init_trader() -> Trader | None:
    _client: CoinbaseClient | None = None

    has_keys = bool(settings.coinbase_api_key_name and settings.coinbase_api_key_secret)

    if has_keys:
        try:
            _client = CoinbaseClient(
                settings.coinbase_api_key_name,  # type: ignore[arg-type]
                settings.coinbase_api_key_secret,  # type: ignore[arg-type]
            )
        except Exception:  # noqa: BLE001
            logger.exception(
                "Coinbase client failed to initialise — continuing without live order support"
            )

    if not settings.paper_trade and not has_keys:
        logger.warning(
            "LIVE trading requested (PAPER_TRADE=false) but no Coinbase API keys set — "
            "trading disabled. Set COINBASE_API_KEY_NAME + COINBASE_API_KEY_SECRET."
        )
        return None

    try:
        t = build_trader(
            client=_client,
            store=collector.store,
            trade_quote_gbp=settings.trade_quote_gbp,
            profit_target_pct=settings.profit_target_pct,
            stop_loss_pct=settings.stop_loss_pct,
            max_hold_hours=settings.max_hold_hours,
            max_open_trades=settings.max_open_trades,
            paper_trade=settings.paper_trade,
            paper_balance_gbp=settings.paper_balance_gbp,
            min_signal_hold_minutes=settings.min_signal_hold_minutes,
        )
        logger.info(
            "Trading layer initialised paper=%s keys=%s quote=GBP%.2f target=+%.1f%% stop=-%.1f%% cap=%d",
            settings.paper_trade,
            has_keys,
            settings.trade_quote_gbp,
            settings.profit_target_pct,
            settings.stop_loss_pct,
            settings.max_open_trades,
        )
        return t
    except Exception:  # noqa: BLE001
        logger.exception("Trading layer failed to initialise")
        return None


trader = _init_trader()


# ── Background loops ──────────────────────────────────────────────────────────


def _collector_loop(app_collector: BitcoinNetworkCollector, app_settings: Settings) -> None:
    while not stop_event.is_set():
        try:
            app_collector.collect_once()
            # After each collection cycle, let the trader evaluate the fresh signal.
            if trader is not None:
                try:
                    trader.tick(app_collector.latest_signal)
                except Exception:  # noqa: BLE001
                    logger.exception("Trader tick (post-cycle) failed")
        except Exception as exc:  # noqa: BLE001
            logger.exception("Collection cycle failed: %s", exc)
            app_collector.latest_cycle = {"status": "error", "error": str(exc)}
        stop_event.wait(app_settings.collection_interval_seconds)


_MONITOR_INTERVAL_S = 15  # exit-condition check cadence between collection cycles


def _trader_monitor_loop() -> None:
    """Checks exit conditions every _MONITOR_INTERVAL_S seconds between collection cycles."""
    while not stop_event.is_set():
        if trader is None:
            stop_event.wait(_MONITOR_INTERVAL_S)
            continue
        try:
            if collector.store.get_open_trades(limit=1):
                trader.tick(collector.latest_signal)
        except Exception:  # noqa: BLE001
            logger.exception("Trader monitor loop failed")
        stop_event.wait(_MONITOR_INTERVAL_S)


@asynccontextmanager
async def lifespan(_: FastAPI):
    collector_thread = threading.Thread(
        target=_collector_loop,
        args=(collector, settings),
        daemon=True,
        name="bitcoin-mapper-collector",
    )
    collector_thread.start()

    if trader is not None:
        monitor_thread = threading.Thread(
            target=_trader_monitor_loop,
            daemon=True,
            name="bitcoin-mapper-trader-monitor",
        )
        monitor_thread.start()

    yield
    stop_event.set()
    collector_thread.join(timeout=2)


# ── FastAPI app ───────────────────────────────────────────────────────────────

app = FastAPI(title="Bitcoin Network Mapper", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", response_class=HTMLResponse)
def home() -> HTMLResponse:
    """Serve the bundled dashboard shell."""
    return HTMLResponse(_render_index_html())


@app.get("/api/status")
def status() -> dict[str, object]:
    """Return collector status."""
    return {
        **collector.latest_cycle,
        "rpc_configured": bool(settings.bitcoin_rpc_url),
        "traffic_telemetry_available": bool(collector.store.latest_nodes_with_traffic(limit=1)),
    }


@app.get("/api/health")
def health() -> JSONResponse:
    """Report stack freshness: snapshot age, RPC liveness, chain-tip age.

    Returns HTTP 200 with ``ok=true`` when all checks pass, HTTP 503 with
    ``ok=false`` when any check fails. The response body always includes the
    individual check details so the dashboard can surface *why* the stack is
    unhealthy. The Docker healthcheck uses the HTTP status to decide whether
    to mark the container unhealthy (and trigger autoheal).
    """
    report = collector.health().as_dict()
    status_code = 200 if report["ok"] else 503
    return JSONResponse(content=report, status_code=status_code)


@app.get("/api/summary")
def summary() -> dict[str, object]:
    """Return a summary of the latest known network state."""
    return collector.store.summary()


@app.get("/api/nodes")
def nodes(limit: int = Query(default=500, ge=1, le=5000)) -> list[dict[str, object]]:
    """Return latest node records."""
    return collector.store.latest_nodes(limit=limit)


@app.get("/api/snapshots")
def snapshots(limit: int = Query(default=50, ge=1, le=500)) -> list[dict[str, object]]:
    """Return recent collection cycles."""
    return collector.store.snapshot_history(limit=limit)


@app.get("/api/bandwidth/history")
def bandwidth_history(limit: int = Query(default=100, ge=10, le=500)) -> dict[str, object]:
    """Return bandwidth time series with moving averages and trend direction."""
    return collector.store.bandwidth_history(limit=limit)


@app.get("/api/mempool/history")
def mempool_history(limit: int = Query(default=100, ge=10, le=500)) -> dict[str, object]:
    """Return mempool time series for transaction-flow analysis."""
    return collector.store.mempool_history(limit=limit)


@app.get("/api/prediction")
def prediction(limit: int = Query(default=200, ge=30, le=1000)) -> dict[str, object]:
    """Return ML prediction: bandwidth anomaly signal + price direction probability."""
    if limit == 200 and collector.latest_prediction:
        return collector.latest_prediction
    history = collector.store.bandwidth_history(limit=limit)
    result = run_prediction(history["history"])
    return {
        "trained": result.trained,
        "proba_up": result.proba_up,
        "signal": result.signal,
        "signal_short": result.signal_short,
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


@app.get("/api/signal")
def signal() -> dict[str, object]:
    """Return the latest cached ML signal — lightweight endpoint for upstream integration."""
    if not collector.latest_signal:
        return {
            "snapshot_id": None,
            "snapshot_at": None,
            "trained": False,
            "gated": True,
            "signal": "WAIT",
            "signal_detail": "No collection cycle completed yet.",
            "proba_up": 0.5,
            "zscore": 0.0,
            "persistence": 0,
            "anomaly": False,
            "lookahead_cycles": 6,
            "lookahead_seconds": 6 * settings.collection_interval_seconds,
            "wf_accuracy": None,
            "wf_fired_precision": None,
            "wf_fired_mean_return_pct": None,
            "n_samples": 0,
            "message": "Awaiting first collection cycle.",
        }
    return collector.latest_signal


@app.get("/api/traffic/countries")
def traffic_countries(limit: int = Query(default=20, ge=1, le=200)) -> list[dict[str, object]]:
    """Return current traffic grouped by country."""
    return collector.store.latest_traffic_by_country(limit=limit)


@app.get("/api/node")
def node() -> dict[str, object]:
    """Return the embedded Bitcoin node status."""
    return collector.node_status()


@app.post("/api/collect")
def collect() -> dict[str, object]:
    """Trigger an immediate collection cycle."""
    return collector.collect_once()


# ── Trading endpoints ─────────────────────────────────────────────────────────


@app.get("/api/portfolio")
def portfolio() -> dict[str, object]:
    """Return current trading portfolio state: balances, positions, and P&L summary.

    Includes live BTC-GBP spot price for unrealised P&L on all open trades.
    When Coinbase API keys are not configured, returns configured=false.
    """
    configured = trader is not None
    paper = settings.paper_trade
    keys_present = bool(settings.coinbase_api_key_name and settings.coinbase_api_key_secret)

    open_trades = collector.store.get_open_trades()
    stats = collector.store.trade_stats()

    # Live spot price for unrealised P&L (no auth needed).
    spot_gbp: float | None = None
    positions: list[dict[str, object]] = []
    total_unrealised_pnl_gbp = 0.0
    total_unrealised_cost_gbp = 0.0

    if open_trades:
        spot_gbp = _get_spot_cached()
    if spot_gbp is not None:
        from app.coinbase_client import TAKER_FEE_PCT as _FEE

        for open_trade in open_trades:
            qty = float(open_trade["quantity_btc"])
            cost = float(open_trade["quote_gbp"])
            proceeds = spot_gbp * qty * (1.0 - _FEE)
            unrealised_pnl_gbp = round(proceeds - cost, 4)
            unrealised_pnl_pct = round(unrealised_pnl_gbp / cost * 100.0, 4) if cost else 0.0
            total_unrealised_pnl_gbp += unrealised_pnl_gbp
            total_unrealised_cost_gbp += cost
            positions.append(
                {
                    "id": open_trade["id"],
                    "opened_at": open_trade["opened_at"],
                    "entry_price": open_trade["entry_price"],
                    "quantity_btc": open_trade["quantity_btc"],
                    "quote_gbp": open_trade["quote_gbp"],
                    "fee_open": open_trade.get("fee_open"),
                    "paper_trade": bool(open_trade.get("paper_trade", 1)),
                    "current_price_gbp": spot_gbp,
                    "unrealised_pnl_gbp": unrealised_pnl_gbp,
                    "unrealised_pnl_pct": unrealised_pnl_pct,
                }
            )
    else:
        for open_trade in open_trades:
            positions.append(
                {
                    "id": open_trade["id"],
                    "opened_at": open_trade["opened_at"],
                    "entry_price": open_trade["entry_price"],
                    "quantity_btc": open_trade["quantity_btc"],
                    "quote_gbp": open_trade["quote_gbp"],
                    "fee_open": open_trade.get("fee_open"),
                    "paper_trade": bool(open_trade.get("paper_trade", 1)),
                    "current_price_gbp": None,
                    "unrealised_pnl_gbp": None,
                    "unrealised_pnl_pct": None,
                }
            )

    position: dict[str, object] | None = positions[-1] if positions else None
    total_unrealised_pnl_pct = (
        round(total_unrealised_pnl_gbp / total_unrealised_cost_gbp * 100.0, 4)
        if total_unrealised_cost_gbp
        else None
    )

    balances = trader.cached_balance if trader else {"gbp": None, "btc": None}

    return {
        "configured": configured,
        "paper_trade": paper,
        "keys_present": keys_present,
        "paper_balance_gbp": settings.paper_balance_gbp,
        "trade_quote_gbp": settings.trade_quote_gbp,
        "profit_target_pct": settings.profit_target_pct,
        "stop_loss_pct": settings.stop_loss_pct,
        "max_hold_hours": settings.max_hold_hours,
        "min_signal_hold_minutes": settings.min_signal_hold_minutes,
        "signal_exit_min_net_pct": SIGNAL_EXIT_MIN_NET_PCT,
        "rotation_min_net_pct": ROTATION_MIN_NET_PCT,
        "max_open_trades": settings.max_open_trades,
        "gbp_balance": balances["gbp"],
        "btc_balance": balances["btc"],
        "position_count": len(positions),
        "positions": positions,
        "position": position,
        "total_unrealised_pnl_gbp": round(total_unrealised_pnl_gbp, 4)
        if positions and spot_gbp is not None
        else None,
        "total_unrealised_pnl_pct": total_unrealised_pnl_pct,
        "stats": stats,
    }


@app.get("/api/trades")
def trades(limit: int = Query(default=50, ge=1, le=500)) -> list[dict[str, object]]:
    """Return recent trade history, newest first."""
    return collector.store.trade_history(limit=limit)


@app.get("/metrics")
def metrics() -> Response:
    """Expose Prometheus metrics."""
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


def run() -> None:
    """Start the API server."""
    configure_logging(settings, "bitcoin_network_mapper.server")
    uvicorn.run(app, host=settings.http_host, port=settings.http_port)


if __name__ == "__main__":
    run()
