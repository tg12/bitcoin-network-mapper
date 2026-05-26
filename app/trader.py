"""Signal-driven BTC-GBP trader backed by Coinbase Advanced Trade API.

Paper mode requires NO Coinbase API keys.
Live mode requires COINBASE_API_KEY_NAME + COINBASE_API_KEY_SECRET.

Safety model
-----------
  1. PAPER_TRADE=true by default — no real orders placed until explicitly opted in.
  2. Paper mode works with client=None — simulates against a virtual GBP pot.
  3. Balance gate: never opens if available GBP < TRADE_QUOTE_GBP.
  4. Minimum balance reserve: RESERVE_GBP (default 5.0) always kept in wallet.
  5. Fee-aware exit: net P&L = gross move - round-trip fees (1.2%).  Profit target
     is expressed as net-of-fees so the model always makes what you specify.
  6. Stop loss prevents runaway losses on a bad BULLISH call.
  7. Max hold time: position force-closes after MAX_HOLD_HOURS regardless.
  8. Position cap: multiple entries are allowed, but open trades are capped.
  9. Signal gate: only opens on a confirmed, non-gated BULLISH signal (persistence
     already baked into the gating logic in predictor.py).
  10. Bearish de-risk: confirmed, non-gated BEARISH signals close open trades.
  11. Minimum bearish hold: signal-based de-risk waits until each trade has been
      open for MIN_SIGNAL_HOLD_MINUTES to avoid churn exits right after entry.
  12. Signal exit floor: BEARISH de-risk does not crystallize losses; trade must be
      at or above SIGNAL_EXIT_MIN_NET_PCT (default 0.0% net).
  13. Capacity rotation: when at MAX_OPEN_TRADES and a new BULLISH signal arrives,
      close the currently best profitable trade and rotate into a fresh entry.
  14. Snapshot dedup: never opens twice on the same snapshot_id.
  15. Order failure abort: if the exchange rejects a BUY, no position is recorded.

Fee model (conservative, Coinbase Advanced Trade standard tier)
---------------------------------------------------------------
  Taker fee: 0.6% per leg.
  Round-trip: 1.2%.
  Example with PROFIT_TARGET_PCT=2.0:
    Exit when net P&L >= +2.0%
    i.e. gross move from entry must be >= +3.2%
  Example STOP_LOSS_PCT=2.0:
    Exit when gross drop from entry >= -2.0% (before fee subtraction — already losing)

Virtual balance (paper mode, no keys)
--------------------------------------
  Starts at PAPER_BALANCE_GBP (default £100).
  Current balance = starting_balance + sum(closed_trade_pnl) - open_trade_quote_sum.
  Computed deterministically from the trades table — survives restarts.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from app.coinbase_client import (
    CoinbaseClient,
    CoinbaseError,
    OrderExecution,
    TAKER_FEE_PCT,
    get_spot_price_gbp,
)
from app.store import MapperStore, utc_now

logger = logging.getLogger("bitcoin_network_mapper.trader")

# ── Constants ─────────────────────────────────────────────────────────────────
RESERVE_GBP = 5.0  # minimum GBP kept un-traded
MIN_TRADE_GBP = 1.0  # Coinbase minimum order size
BALANCE_TTL_S = 60.0  # re-fetch balance at most every 60s
PRICE_TTL_S = 10.0  # re-fetch spot price at most every 10s
SIGNAL_EXIT_MIN_NET_PCT = 0.0  # signal-based exits do not crystallize losses
ROTATION_MIN_NET_PCT = 0.0  # cap-rotation closes only trades above this net threshold


@dataclass(frozen=True)
class ExecutionValues:
    """Coherent trade execution values ready to persist."""

    price_gbp: float
    quantity_btc: float
    fee_gbp: float
    net_value_gbp: float


class Trader:
    """Holds and manages a capped set of BTC-GBP positions driven by the ML signal.

    ``client`` may be None when running in paper mode without Coinbase API keys.
    In that case a virtual GBP balance is simulated from the trades table.

    Thread-safe: all state mutations are protected by ``_lock``.
    """

    def __init__(
        self,
        client: CoinbaseClient | None,
        store: MapperStore,
        trade_quote_gbp: float,
        profit_target_pct: float,
        stop_loss_pct: float,
        max_hold_hours: int,
        max_open_trades: int,
        paper_trade: bool,
        paper_balance_gbp: float = 100.0,
        min_signal_hold_minutes: int = 60,
    ) -> None:
        self.client = client
        self.store = store
        self.trade_quote_gbp = max(trade_quote_gbp, MIN_TRADE_GBP)
        self.profit_target_pct = profit_target_pct
        self.stop_loss_pct = stop_loss_pct
        self.max_hold_seconds = max_hold_hours * 3600
        self.min_signal_hold_seconds = max(0, min_signal_hold_minutes) * 60
        self.max_open_trades = max(1, max_open_trades)
        self.paper_trade = paper_trade
        self._paper_balance_gbp = paper_balance_gbp
        self._lock = threading.Lock()

        # Cached live balances — refreshed every BALANCE_TTL_S (live mode only).
        self._cached_gbp: float = 0.0
        self._cached_btc: float = 0.0
        self._balance_refreshed: float = 0.0

        # Cached spot price (public endpoint, available in both modes).
        self._cached_price: float | None = None
        self._price_refreshed: float = 0.0

        # Snapshot dedup.
        self._last_seen_snapshot: int | None = None

        keys_present = client is not None
        if paper_trade:
            mode_desc = (
                "PAPER (no keys needed)"
                if not keys_present
                else "PAPER (keys present but not used for orders)"
            )
        else:
            mode_desc = "LIVE" if keys_present else "LIVE — WARNING: no keys, orders will fail"

        logger.info(
            "Trader ready mode=%s quote=GBP%.2f target=+%.1f%%(net) stop=-%.1f%%(gross) "
            "max_hold=%dh min_signal_hold=%dm cap=%d reserve=GBP%.2f paper_pot=GBP%.2f",
            mode_desc,
            trade_quote_gbp,
            profit_target_pct,
            stop_loss_pct,
            max_hold_hours,
            min_signal_hold_minutes,
            self.max_open_trades,
            RESERVE_GBP,
            paper_balance_gbp,
        )

        open_trades = self.store.get_open_trades()
        if open_trades:
            logger.info(
                "Resuming %d open trade(s) quote=GBP%.2f qty=%.8f BTC",
                len(open_trades),
                sum(float(trade["quote_gbp"]) for trade in open_trades),
                sum(float(trade["quantity_btc"]) for trade in open_trades),
            )

    # ── Public interface ──────────────────────────────────────────────────────

    def tick(self, signal: dict) -> None:
        """Called from the trader loop every ~30 s and after each collection cycle.

        Evaluates entry and exit conditions with the latest signal and price.
        """
        with self._lock:
            open_trades = self.store.get_open_trades()
            for open_trade in open_trades:
                self._check_exit(open_trade)
            remaining_open = self.store.get_open_trades()
            if remaining_open and self._should_close_on_bearish_signal(signal):
                # Signal exits are intentionally delayed to avoid immediate churn
                # after entry while still allowing stop-loss and max-hold exits.
                for open_trade in remaining_open:
                    if not self._is_bearish_exit_hold_satisfied(open_trade):
                        continue
                    price = self._get_price()
                    if not price:
                        logger.debug("Bearish de-risk skipped — no price available")
                        break
                    net_pnl_pct = self._net_pnl_pct(open_trade, price)
                    if net_pnl_pct < SIGNAL_EXIT_MIN_NET_PCT:
                        logger.info(
                            "Bearish de-risk skipped trade=%s net=%.2f%% min=%.2f%%",
                            open_trade.get("id"),
                            net_pnl_pct,
                            SIGNAL_EXIT_MIN_NET_PCT,
                        )
                        continue
                    self._close_position(open_trade, price, "signal_bearish")
            self._check_entry(signal, open_count=len(self.store.get_open_trades()))

    @property
    def cached_balance(self) -> dict[str, object]:
        """Read-only snapshot of last known balances (no network call).

        In paper mode without keys, returns the computed virtual balance.
        """
        if self.client is None:
            gbp = self._virtual_gbp_balance()
            open_trades = self.store.get_open_trades()
            btc = sum(float(trade["quantity_btc"]) for trade in open_trades)
            return {"gbp": round(gbp, 4), "btc": round(btc, 8)}
        return {
            "gbp": round(self._cached_gbp, 4),
            "btc": round(self._cached_btc, 8),
        }

    # ── Entry logic ───────────────────────────────────────────────────────────

    @staticmethod
    def _should_close_on_bearish_signal(signal: dict) -> bool:
        """Return True when the current signal should flatten open exposure."""
        return bool(
            signal.get("trained", False)
            and not signal.get("gated", True)
            and signal.get("signal") == "BEARISH"
        )

    def _is_bearish_exit_hold_satisfied(self, trade: dict) -> bool:
        """Return True when signal-based de-risk may close this trade."""
        if self.min_signal_hold_seconds <= 0:
            return True

        opened_at = self._parse_ts(trade.get("opened_at"))
        if opened_at is None:
            return True

        held_seconds = (datetime.now(timezone.utc) - opened_at).total_seconds()
        if held_seconds >= self.min_signal_hold_seconds:
            return True

        logger.info(
            "Bearish de-risk delayed trade=%s held=%.0fs min_required=%.0fs",
            trade.get("id"),
            held_seconds,
            self.min_signal_hold_seconds,
        )
        return False

    def _check_entry(self, signal: dict, open_count: int) -> None:
        trained = signal.get("trained", False)
        gated = signal.get("gated", True)
        sig = signal.get("signal", "WAIT")
        snap_id = signal.get("snapshot_id")

        if not trained or gated or sig != "BULLISH":
            return

        if snap_id is not None and snap_id == self._last_seen_snapshot:
            return  # already evaluated this cycle
        if snap_id is not None and self.store.trade_exists_for_snapshot(snap_id):
            logger.info("Entry skipped — snapshot_id=%s already has a recorded trade", snap_id)
            self._last_seen_snapshot = snap_id
            return

        price = self._get_price()
        if not price:
            logger.debug("Entry skipped — no price available")
            return

        if open_count >= self.max_open_trades:
            candidate = self._best_profitable_trade_for_rotation(
                self.store.get_open_trades(), price
            )
            if candidate is None:
                logger.info(
                    "Entry skipped — open trade cap reached count=%d cap=%d and no profitable trade to rotate",
                    open_count,
                    self.max_open_trades,
                )
                self._last_seen_snapshot = snap_id
                return

            candidate_net = self._net_pnl_pct(candidate, price)
            logger.info(
                "Cap rotation trade=%s net=%.2f%% -> open fresh BULLISH entry",
                candidate.get("id"),
                candidate_net,
            )
            self._close_position(candidate, price, "rotation_take_profit")
            open_count = len(self.store.get_open_trades())
            if open_count >= self.max_open_trades:
                logger.warning(
                    "Cap rotation failed to free slot count=%d cap=%d",
                    open_count,
                    self.max_open_trades,
                )
                self._last_seen_snapshot = snap_id
                return

        balance = self._get_balance()
        usable = balance - RESERVE_GBP

        if usable < self.trade_quote_gbp:
            logger.info(
                "Entry skipped — insufficient GBP usable=%.2f (balance=%.2f reserve=%.2f) needed=%.2f",
                usable,
                balance,
                RESERVE_GBP,
                self.trade_quote_gbp,
            )
            self._last_seen_snapshot = snap_id
            return

        if self.trade_quote_gbp < MIN_TRADE_GBP:
            logger.warning(
                "Entry skipped — trade_quote_gbp=%.2f below Coinbase minimum=%.2f",
                self.trade_quote_gbp,
                MIN_TRADE_GBP,
            )
            return

        self._open_position(price, snap_id, signal)

    # ── Exit logic ────────────────────────────────────────────────────────────

    def _check_exit(self, trade: dict) -> None:
        price = self._get_price()
        if not price:
            logger.debug("Exit check skipped — no price available")
            return

        entry = float(trade["entry_price"])
        qty = float(trade["quantity_btc"])
        cost = float(trade["quote_gbp"])
        opened_at = self._parse_ts(trade["opened_at"])
        held_s = (datetime.now(timezone.utc) - opened_at).total_seconds() if opened_at else 0

        # Exact net P&L — identical to what _close_position stores in pnl_pct.
        net_pnl_pct = self._net_pnl_pct(trade, price)

        # Stop-loss is gross (before fees) — prevents fee math from delaying a cut.
        gross_pct = (price - entry) / entry * 100.0

        reason: str | None = None
        if net_pnl_pct >= self.profit_target_pct:
            reason = "profit_target"
        elif gross_pct <= -self.stop_loss_pct:
            reason = "stop_loss"
        elif held_s >= self.max_hold_seconds:
            reason = "max_hold"

        logger.debug(
            "Exit check trade=%s price=%.2f entry=%.2f gross=%.2f%% net=%.2f%% held=%.0fs -> %s",
            trade["id"],
            price,
            entry,
            gross_pct,
            net_pnl_pct,
            held_s,
            reason or "hold",
        )

        if reason:
            self._close_position(trade, price, reason)

    @staticmethod
    def _net_pnl_pct(trade: dict, price: float) -> float:
        """Return estimated net P&L percent using the same fee model as close persistence."""
        qty = float(trade["quantity_btc"])
        cost = float(trade["quote_gbp"])
        if cost <= 0.0:
            return 0.0
        fee_close_est = price * qty * TAKER_FEE_PCT
        net_proceeds = price * qty - fee_close_est
        return (net_proceeds - cost) / cost * 100.0

    def _best_profitable_trade_for_rotation(
        self, open_trades: list[dict[str, object]], price: float
    ) -> dict[str, object] | None:
        """Return the most profitable open trade (net) when above break-even."""
        best_trade: dict[str, object] | None = None
        best_net = float("-inf")
        for trade in open_trades:
            net_pnl_pct = self._net_pnl_pct(trade, price)
            if net_pnl_pct <= ROTATION_MIN_NET_PCT:
                continue
            if net_pnl_pct > best_net:
                best_net = net_pnl_pct
                best_trade = trade
        return best_trade

    # ── Order execution ───────────────────────────────────────────────────────

    def _open_position(self, price: float, snap_id: int | None, signal: dict | None = None) -> None:
        quote = self.trade_quote_gbp
        fee_open = quote * TAKER_FEE_PCT
        qty_btc = (quote - fee_open) / price  # rough BTC received after fee
        opened_signal = str((signal or {}).get("signal", ""))
        opened_signal_detail = str((signal or {}).get("signal_detail", ""))
        opened_proba_up = self._as_float((signal or {}).get("proba_up"))
        opened_zscore = self._as_float((signal or {}).get("zscore"))
        opened_persistence = self._as_int((signal or {}).get("persistence"))

        if self.paper_trade:
            logger.warning(
                "[PAPER] OPEN BUY %.8f BTC @ GBP%.2f  quote=GBP%.2f  fee_est=GBP%.4f",
                qty_btc,
                price,
                quote,
                fee_open,
            )
            order_id = ""
        else:
            try:
                resp = self.client.place_market_buy(quote)
                order_id = (
                    (resp.get("success_response") or {}).get("order_id")
                    or (resp.get("order") or {}).get("order_id")
                    or ""
                )
                live_fill = self._load_live_execution(order_id, side="BUY")
                if live_fill is None:
                    logger.error(
                        "BUY order_id=%s did not produce a settled fill; position NOT opened",
                        order_id or "<missing>",
                    )
                    self._last_seen_snapshot = snap_id
                    return
                price = live_fill.price_gbp
                qty_btc = live_fill.quantity_btc
                fee_open = live_fill.fee_gbp
                quote = live_fill.net_value_gbp
                logger.warning("LIVE BUY placed order_id=%s quote=GBP%.2f", order_id, quote)
            except CoinbaseError:
                logger.exception("BUY order rejected — position NOT opened")
                self._last_seen_snapshot = snap_id
                return

        self.store.open_trade(
            entry_price=price,
            quantity_btc=qty_btc,
            quote_gbp=quote,
            fee_open=fee_open,
            paper_trade=self.paper_trade,
            opened_snapshot_id=snap_id,
            opened_signal=opened_signal,
            opened_signal_detail=opened_signal_detail,
            opened_proba_up=opened_proba_up,
            opened_zscore=opened_zscore,
            opened_persistence=opened_persistence,
            order_id_buy=order_id,
        )
        self._last_seen_snapshot = snap_id
        logger.info(
            "Position opened snapshot=%s signal=%s entry=GBP%.2f qty=%.8f BTC target=+%.1f%%net stop=-%.1f%%gross",
            snap_id,
            opened_signal or "UNKNOWN",
            price,
            qty_btc,
            self.profit_target_pct,
            self.stop_loss_pct,
        )

    def _close_position(self, trade: dict, price: float, reason: str) -> None:
        qty = float(trade["quantity_btc"])
        fee_close = price * qty * TAKER_FEE_PCT
        proceeds = price * qty - fee_close
        cost = float(trade["quote_gbp"])
        pnl_gbp = round(proceeds - cost, 6)
        pnl_pct = round(pnl_gbp / cost * 100.0, 4) if cost else 0.0
        trade_is_paper = bool(trade.get("paper_trade", 1))

        if trade_is_paper:
            logger.warning(
                "[PAPER] CLOSE SELL %.8f BTC @ GBP%.2f  pnl=GBP%.4f (%.2f%%)  reason=%s",
                qty,
                price,
                pnl_gbp,
                pnl_pct,
                reason,
            )
            order_id = ""
        else:
            try:
                resp = self.client.place_market_sell(qty)
                order_id = (
                    (resp.get("success_response") or {}).get("order_id")
                    or (resp.get("order") or {}).get("order_id")
                    or ""
                )
                logger.warning(
                    "LIVE SELL placed order_id=%s qty=%.8f BTC reason=%s",
                    order_id,
                    qty,
                    reason,
                )
                live_fill = self._load_live_execution(order_id, side="SELL")
                if live_fill is None:
                    logger.error(
                        "SELL order_id=%s did not produce a full settled fill; leaving trade open for manual reconciliation",
                        order_id or "<missing>",
                    )
                    return
                price = live_fill.price_gbp
                fee_close = live_fill.fee_gbp
                proceeds = live_fill.net_value_gbp
                pnl_gbp = round(proceeds - cost, 6)
                pnl_pct = round(pnl_gbp / cost * 100.0, 4) if cost else 0.0
            except CoinbaseError:
                logger.exception(
                    "SELL order rejected — position NOT closed on exchange. Manual intervention needed."
                )
                return

        self.store.close_trade(
            trade_id=int(trade["id"]),
            exit_price=price,
            fee_close=fee_close,
            pnl_gbp=pnl_gbp,
            pnl_pct=pnl_pct,
            close_reason=reason,
            order_id_sell=order_id,
        )
        logger.info("Position closed reason=%s pnl=GBP%.4f (%.2f%%)", reason, pnl_gbp, pnl_pct)

    # ── Cached price / balance ────────────────────────────────────────────────

    def _get_price(self) -> float | None:
        now = time.monotonic()
        if now - self._price_refreshed >= PRICE_TTL_S:
            p = get_spot_price_gbp()
            if p is not None:
                self._cached_price = p
                self._price_refreshed = now
        return self._cached_price

    def _get_balance(self) -> float:
        """Return available GBP. Uses virtual pot in paper mode with no keys."""
        if self.client is None:
            return self._virtual_gbp_balance()
        now = time.monotonic()
        if now - self._balance_refreshed >= BALANCE_TTL_S:
            try:
                self._cached_gbp = self.client.get_gbp_balance()
                self._cached_btc = self.client.get_btc_balance()
                self._balance_refreshed = now
                logger.debug(
                    "Balance refreshed GBP=%.2f BTC=%.8f", self._cached_gbp, self._cached_btc
                )
            except CoinbaseError:
                logger.warning("Balance refresh failed — using cached value", exc_info=True)
        return self._cached_gbp

    def _virtual_gbp_balance(self) -> float:
        """Compute simulated GBP balance from paper trades.

        balance = starting_pot + sum(closed P&L) - open_trade_quote_sum
        Deterministic from the trades table — survives restarts.
        """
        stats = self.store.trade_stats()
        return (
            self._paper_balance_gbp
            + float(stats.get("total_pnl_gbp") or 0.0)
            - float(stats.get("open_quote_gbp") or 0.0)
        )

    def _load_live_execution(self, order_id: str, side: str) -> ExecutionValues | None:
        """Return reconciled live execution values, or None if the fill is unsafe to trust."""
        if self.client is None or not order_id:
            return None
        execution = self.client.wait_for_order_execution(order_id)
        if execution is None:
            logger.error("Order reconciliation failed order_id=%s side=%s", order_id, side)
            return None
        values = self._execution_values(execution, side)
        if values is None:
            logger.error(
                "Order reconciliation incomplete order_id=%s side=%s status=%s completion=%.2f%%",
                order_id,
                side,
                execution.status or "UNKNOWN",
                execution.completion_percentage,
            )
            return None
        return values

    @staticmethod
    def _execution_values(execution: OrderExecution, side: str) -> ExecutionValues | None:
        """Convert Coinbase order details into persisted cash-flow values."""
        status = execution.status.upper()
        if status != "FILLED" or not execution.settled:
            return None
        if execution.filled_size <= 0.0:
            return None

        price = execution.average_filled_price
        fee = execution.total_fees or 0.0
        gross_value = execution.filled_value
        net_value = execution.total_value_after_fees

        if side == "BUY":
            if price is None:
                if gross_value is None:
                    return None
                price = gross_value / execution.filled_size
            if gross_value is None:
                gross_value = price * execution.filled_size
            if net_value is None:
                net_value = gross_value + fee
        elif side == "SELL":
            if price is None:
                if gross_value is None:
                    return None
                price = gross_value / execution.filled_size
            if gross_value is None:
                gross_value = price * execution.filled_size
            if net_value is None:
                net_value = gross_value - fee
        else:
            return None

        if net_value <= 0.0 or gross_value <= 0.0 or price <= 0.0:
            return None

        return ExecutionValues(
            price_gbp=price,
            quantity_btc=execution.filled_size,
            fee_gbp=fee,
            net_value_gbp=net_value,
        )

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _parse_ts(ts: str | None) -> datetime | None:
        if not ts:
            return None
        try:
            return datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            return None

    @staticmethod
    def _as_float(value: object) -> float | None:
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _as_int(value: object) -> int | None:
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None


def build_trader(
    client: CoinbaseClient | None,
    store: MapperStore,
    trade_quote_gbp: float,
    profit_target_pct: float,
    stop_loss_pct: float,
    max_hold_hours: int,
    max_open_trades: int,
    paper_trade: bool,
    paper_balance_gbp: float = 100.0,
    min_signal_hold_minutes: int = 60,
) -> Trader:
    """Return a configured Trader instance.

    ``client`` may be None when paper_trade=True — no Coinbase keys needed.
    """
    return Trader(
        client=client,
        store=store,
        trade_quote_gbp=trade_quote_gbp,
        profit_target_pct=profit_target_pct,
        stop_loss_pct=stop_loss_pct,
        max_hold_hours=max_hold_hours,
        max_open_trades=max_open_trades,
        paper_trade=paper_trade,
        paper_balance_gbp=paper_balance_gbp,
        min_signal_hold_minutes=min_signal_hold_minutes,
    )
