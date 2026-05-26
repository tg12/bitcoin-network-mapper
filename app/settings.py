"""Application configuration helpers."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path


DEFAULT_DNS_SEEDS = (
    "seed.bitcoin.sipa.be",
    "dnsseed.bluematt.me",
    "dnsseed.bitcoin.dashjr.org",
    "seed.bitcoinstats.com",
    "seed.bitcoin.jonasschnelli.ch",
    "seed.btc.petertodd.net",
)


@dataclass(frozen=True)
class Settings:
    """Static runtime configuration for the mapper stack."""

    bitcoin_node_host: str
    bitcoin_node_port: int
    bitcoin_rpc_url: str | None
    bitcoin_rpc_user: str | None
    bitcoin_rpc_password: str | None
    embedded_bitcoind_enabled: bool
    maxmind_db_root: Path
    storage_path: Path
    collection_interval_seconds: int
    request_timeout_seconds: int
    crawl_depth: int
    max_nodes_per_cycle: int
    bootstrap_seeds: tuple[str, ...]
    http_host: str
    http_port: int
    log_level: str
    app_log_path: Path
    # ── Coinbase / trading ────────────────────────────────────────────────────
    coinbase_api_key_name: str | None
    coinbase_api_key_secret: str | None
    trade_quote_gbp: float  # GBP spent per trade (default 10)
    profit_target_pct: float  # net profit % to close (after fees, default 1.5)
    stop_loss_pct: float  # gross % drop from entry to cut loss (default 2.0)
    max_hold_hours: int  # force-close position after N hours (default 24)
    min_signal_hold_minutes: int  # ignore bearish de-risk before this hold time
    max_open_trades: int  # max concurrent open trades (default 3)
    paper_trade: bool  # True = log only, no real orders (default True)
    paper_balance_gbp: float  # simulated starting pot for paper mode (default 100.0)


def _split_csv(value: str) -> tuple[str, ...]:
    items = [item.strip() for item in value.split(",")]
    return tuple(item for item in items if item)


def load_settings() -> Settings:
    """Return settings from the process environment."""
    # PEM key stored with literal \n in env — restore real newlines.
    raw_secret = os.getenv("COINBASE_API_KEY_SECRET") or ""
    coinbase_secret = raw_secret.replace("\\n", "\n") or None

    return Settings(
        bitcoin_node_host=os.getenv("BITCOIN_NODE_HOST", "bitcoind"),
        bitcoin_node_port=int(os.getenv("BITCOIN_NODE_PORT", "8333")),
        bitcoin_rpc_url=os.getenv("BITCOIN_RPC_URL", "http://bitcoind:8332/") or None,
        bitcoin_rpc_user=os.getenv("BITCOIN_RPC_USER", "mapper") or None,
        bitcoin_rpc_password=os.getenv("BITCOIN_RPC_PASSWORD", "mapper-dev-password") or None,
        embedded_bitcoind_enabled=os.getenv("EMBEDDED_BITCOIND_ENABLED", "true").lower()
        not in ("0", "false", "no"),
        maxmind_db_root=Path(os.getenv("MAXMIND_DB_ROOT", "./maxmind_databases")),
        storage_path=Path(os.getenv("STORAGE_PATH", "./data/network_map.sqlite3")),
        collection_interval_seconds=int(os.getenv("COLLECTION_INTERVAL_SECONDS", "600")),
        request_timeout_seconds=int(os.getenv("REQUEST_TIMEOUT_SECONDS", "4")),
        crawl_depth=int(os.getenv("CRAWL_DEPTH", "2")),
        max_nodes_per_cycle=int(os.getenv("MAX_NODES_PER_CYCLE", "32")),
        bootstrap_seeds=_split_csv(os.getenv("BOOTSTRAP_DNS_SEEDS", ",".join(DEFAULT_DNS_SEEDS))),
        http_host=os.getenv("HTTP_HOST", "0.0.0.0"),
        http_port=int(os.getenv("HTTP_PORT", "8080")),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        app_log_path=Path(os.getenv("APP_LOG_PATH", "./data/logs/mapper.log")),
        # ── Coinbase / trading ────────────────────────────────────────────────
        coinbase_api_key_name=os.getenv("COINBASE_API_KEY_NAME") or None,
        coinbase_api_key_secret=coinbase_secret,
        trade_quote_gbp=float(os.getenv("TRADE_QUOTE_GBP", "10.0")),
        profit_target_pct=float(os.getenv("PROFIT_TARGET_PCT", "1.5")),
        stop_loss_pct=float(os.getenv("STOP_LOSS_PCT", "2.0")),
        max_hold_hours=int(os.getenv("MAX_HOLD_HOURS", "24")),
        min_signal_hold_minutes=max(0, int(os.getenv("MIN_SIGNAL_HOLD_MINUTES", "60"))),
        max_open_trades=max(1, int(os.getenv("MAX_OPEN_TRADES", "3"))),
        paper_trade=os.getenv("PAPER_TRADE", "true").lower() not in ("0", "false", "no"),
        paper_balance_gbp=float(os.getenv("PAPER_BALANCE_GBP", "100.0")),
    )
