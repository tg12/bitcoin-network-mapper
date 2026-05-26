"""Tests for trade execution reconciliation and P&L persistence."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from app.coinbase_client import OrderExecution
from app.store import MapperStore
from app.trader import Trader


class FakeCoinbaseClient:
    """Minimal Coinbase client double for trader tests."""

    def __init__(
        self,
        buy_execution: OrderExecution | None = None,
        sell_execution: OrderExecution | None = None,
    ) -> None:
        self.buy_execution = buy_execution
        self.sell_execution = sell_execution
        self.buy_order_id = "buy-order-1"
        self.sell_order_id = "sell-order-1"

    def place_market_buy(self, quote_size_gbp: float) -> dict:
        return {"success_response": {"order_id": self.buy_order_id, "quote": quote_size_gbp}}

    def place_market_sell(self, base_size_btc: float) -> dict:
        return {"success_response": {"order_id": self.sell_order_id, "base": base_size_btc}}

    def wait_for_order_execution(
        self,
        order_id: str,
        *,
        attempts: int = 6,
        delay_seconds: float = 0.5,
    ) -> OrderExecution | None:
        if order_id == self.buy_order_id:
            return self.buy_execution
        if order_id == self.sell_order_id:
            return self.sell_execution
        return None


def _filled_execution(
    *,
    order_id: str,
    filled_size: float,
    average_filled_price: float,
    total_fees: float,
    filled_value: float,
    total_value_after_fees: float,
    status: str = "FILLED",
) -> OrderExecution:
    return OrderExecution(
        order_id=order_id,
        status=status,
        completion_percentage=100.0,
        filled_size=filled_size,
        average_filled_price=average_filled_price,
        total_fees=total_fees,
        filled_value=filled_value,
        total_value_after_fees=total_value_after_fees,
        settled=True,
    )


class TraderExecutionTests(unittest.TestCase):
    """Verify live-order reconciliation and persisted P&L."""

    def _store(self) -> MapperStore:
        self.temp_dir = tempfile.TemporaryDirectory()
        return MapperStore(Path(self.temp_dir.name) / "mapper.sqlite3")

    def tearDown(self) -> None:
        temp_dir = getattr(self, "temp_dir", None)
        if temp_dir is not None:
            temp_dir.cleanup()

    def test_live_buy_uses_reconciled_fill_values(self) -> None:
        store = self._store()
        client = FakeCoinbaseClient(
            buy_execution=_filled_execution(
                order_id="buy-order-1",
                filled_size=0.000175,
                average_filled_price=56_800.0,
                total_fees=0.06,
                filled_value=9.94,
                total_value_after_fees=10.00,
            )
        )
        trader = Trader(
            client=client,
            store=store,
            trade_quote_gbp=10.0,
            profit_target_pct=1.5,
            stop_loss_pct=2.0,
            max_hold_hours=24,
            max_open_trades=3,
            paper_trade=False,
        )

        trader._open_position(
            price=55_000.0,
            snap_id=42,
            signal={
                "signal": "BULLISH",
                "signal_detail": "BULLISH - test",
                "proba_up": 0.67,
                "zscore": 2.1,
                "persistence": 3,
            },
        )

        open_trade = store.get_open_trade()
        self.assertIsNotNone(open_trade)
        assert open_trade is not None
        self.assertAlmostEqual(float(open_trade["entry_price"]), 56_800.0)
        self.assertAlmostEqual(float(open_trade["quantity_btc"]), 0.000175)
        self.assertAlmostEqual(float(open_trade["fee_open"]), 0.06)
        self.assertAlmostEqual(float(open_trade["quote_gbp"]), 10.0)
        self.assertEqual(open_trade["opened_snapshot_id"], 42)
        self.assertEqual(open_trade["opened_signal"], "BULLISH")

    def test_live_buy_without_fill_does_not_open_position(self) -> None:
        store = self._store()
        client = FakeCoinbaseClient(
            buy_execution=_filled_execution(
                order_id="buy-order-1",
                filled_size=0.0,
                average_filled_price=0.0,
                total_fees=0.0,
                filled_value=0.0,
                total_value_after_fees=0.0,
                status="FAILED",
            )
        )
        trader = Trader(
            client=client,
            store=store,
            trade_quote_gbp=10.0,
            profit_target_pct=1.5,
            stop_loss_pct=2.0,
            max_hold_hours=24,
            max_open_trades=3,
            paper_trade=False,
        )

        trader._open_position(price=55_000.0, snap_id=42, signal={"signal": "BULLISH"})

        self.assertIsNone(store.get_open_trade())

    def test_live_sell_uses_reconciled_proceeds_for_pnl(self) -> None:
        store = self._store()
        store.open_trade(
            entry_price=56_800.0,
            quantity_btc=0.000175,
            quote_gbp=10.0,
            fee_open=0.06,
            paper_trade=False,
            order_id_buy="buy-order-1",
        )
        open_trade = store.get_open_trade()
        assert open_trade is not None
        client = FakeCoinbaseClient(
            sell_execution=_filled_execution(
                order_id="sell-order-1",
                filled_size=0.000175,
                average_filled_price=58_000.0,
                total_fees=0.061,
                filled_value=10.15,
                total_value_after_fees=10.089,
            )
        )
        trader = Trader(
            client=client,
            store=store,
            trade_quote_gbp=10.0,
            profit_target_pct=1.5,
            stop_loss_pct=2.0,
            max_hold_hours=24,
            max_open_trades=3,
            paper_trade=False,
        )

        trader._close_position(open_trade, price=57_000.0, reason="profit_target")

        history = store.trade_history(limit=1)
        self.assertEqual(history[0]["status"], "closed")
        self.assertAlmostEqual(float(history[0]["exit_price"]), 58_000.0)
        self.assertAlmostEqual(float(history[0]["fee_close"]), 0.061)
        self.assertAlmostEqual(float(history[0]["pnl_gbp"]), 0.089, places=6)
        self.assertAlmostEqual(float(history[0]["pnl_pct"]), 0.89, places=4)

    def test_live_mode_does_not_send_exchange_sell_for_open_paper_trade(self) -> None:
        store = self._store()
        store.open_trade(
            entry_price=56_800.0,
            quantity_btc=0.000175,
            quote_gbp=10.0,
            fee_open=0.06,
            paper_trade=True,
            order_id_buy="",
        )
        open_trade = store.get_open_trade()
        assert open_trade is not None
        client = FakeCoinbaseClient()
        trader = Trader(
            client=client,
            store=store,
            trade_quote_gbp=10.0,
            profit_target_pct=1.5,
            stop_loss_pct=2.0,
            max_hold_hours=24,
            max_open_trades=3,
            paper_trade=False,
        )

        trader._close_position(open_trade, price=58_000.0, reason="profit_target")

        history = store.trade_history(limit=1)
        self.assertEqual(history[0]["status"], "closed")
        self.assertEqual(history[0]["order_id_sell"], "")
        self.assertAlmostEqual(float(history[0]["exit_price"]), 58_000.0)

    def test_exit_profit_target_uses_net_pnl_after_close_fee(self) -> None:
        store = self._store()
        store.open_trade(
            entry_price=56_800.0,
            quantity_btc=0.000175,
            quote_gbp=10.0,
            fee_open=0.06,
            paper_trade=True,
            order_id_buy="",
        )
        open_trade = store.get_open_trade()
        assert open_trade is not None
        trader = Trader(
            client=None,
            store=store,
            trade_quote_gbp=10.0,
            profit_target_pct=1.5,
            stop_loss_pct=2.0,
            max_hold_hours=24,
            max_open_trades=3,
            paper_trade=True,
        )

        trader._cached_price = 57_600.0
        trader._price_refreshed = 1e9
        trader._check_exit(open_trade)
        self.assertIsNotNone(store.get_open_trade())

        trader._cached_price = 58_500.0
        trader._price_refreshed = 1e9
        trader._check_exit(open_trade)
        self.assertIsNone(store.get_open_trade())

    def test_trader_allows_multiple_open_trades_until_cap(self) -> None:
        store = self._store()
        trader = Trader(
            client=None,
            store=store,
            trade_quote_gbp=10.0,
            profit_target_pct=1.5,
            stop_loss_pct=2.0,
            max_hold_hours=24,
            max_open_trades=2,
            paper_trade=True,
        )
        trader._cached_price = 50_000.0
        trader._price_refreshed = 1e9

        trader.tick({"trained": True, "gated": False, "signal": "BULLISH", "snapshot_id": 101})
        trader.tick({"trained": True, "gated": False, "signal": "BULLISH", "snapshot_id": 102})
        trader.tick({"trained": True, "gated": False, "signal": "BULLISH", "snapshot_id": 103})

        open_trades = store.get_open_trades()
        self.assertEqual(len(open_trades), 2)
        self.assertEqual([trade["id"] for trade in open_trades], [1, 2])
        self.assertEqual([trade["opened_snapshot_id"] for trade in open_trades], [101, 102])

    def test_trader_checks_exit_conditions_for_each_open_trade(self) -> None:
        store = self._store()
        store.open_trade(
            entry_price=50_000.0,
            quantity_btc=0.0002,
            quote_gbp=10.0,
            fee_open=0.06,
            paper_trade=True,
        )
        store.open_trade(
            entry_price=50_500.0,
            quantity_btc=0.000198,
            quote_gbp=10.0,
            fee_open=0.06,
            paper_trade=True,
        )
        trader = Trader(
            client=None,
            store=store,
            trade_quote_gbp=10.0,
            profit_target_pct=1.5,
            stop_loss_pct=2.0,
            max_hold_hours=24,
            max_open_trades=3,
            paper_trade=True,
        )

        trader._cached_price = 52_500.0
        trader._price_refreshed = 1e9
        trader.tick({"trained": True, "gated": True, "signal": "WAIT", "snapshot_id": 999})

        self.assertEqual(store.get_open_trades(), [])

    def test_bearish_signal_closes_all_remaining_open_trades(self) -> None:
        store = self._store()
        store.open_trade(
            entry_price=50_000.0,
            quantity_btc=0.0002,
            quote_gbp=10.0,
            fee_open=0.06,
            paper_trade=True,
        )
        store.open_trade(
            entry_price=49_500.0,
            quantity_btc=0.000202,
            quote_gbp=10.0,
            fee_open=0.06,
            paper_trade=True,
        )
        trader = Trader(
            client=None,
            store=store,
            trade_quote_gbp=10.0,
            profit_target_pct=8.0,
            stop_loss_pct=8.0,
            max_hold_hours=24,
            max_open_trades=3,
            paper_trade=True,
            min_signal_hold_minutes=0,
        )

        trader._cached_price = 51_000.0
        trader._price_refreshed = 1e9
        trader.tick({"trained": True, "gated": False, "signal": "BEARISH", "snapshot_id": 777})

        self.assertEqual(store.get_open_trades(), [])
        history = store.trade_history(limit=2)
        self.assertEqual(history[0]["close_reason"], "signal_bearish")
        self.assertEqual(history[1]["close_reason"], "signal_bearish")

    def test_bearish_signal_does_not_close_before_min_hold(self) -> None:
        store = self._store()
        store.open_trade(
            entry_price=50_000.0,
            quantity_btc=0.0002,
            quote_gbp=10.0,
            fee_open=0.06,
            paper_trade=True,
        )
        trader = Trader(
            client=None,
            store=store,
            trade_quote_gbp=10.0,
            profit_target_pct=8.0,
            stop_loss_pct=8.0,
            max_hold_hours=24,
            max_open_trades=3,
            paper_trade=True,
            min_signal_hold_minutes=120,
        )

        trader._cached_price = 49_800.0
        trader._price_refreshed = 1e9
        trader.tick({"trained": True, "gated": False, "signal": "BEARISH", "snapshot_id": 778})

        self.assertEqual(len(store.get_open_trades()), 1)
        history = store.trade_history(limit=1)
        self.assertEqual(history[0]["status"], "open")

    def test_bearish_signal_does_not_close_when_net_negative(self) -> None:
        store = self._store()
        store.open_trade(
            entry_price=50_000.0,
            quantity_btc=0.0002,
            quote_gbp=10.0,
            fee_open=0.06,
            paper_trade=True,
        )
        trader = Trader(
            client=None,
            store=store,
            trade_quote_gbp=10.0,
            profit_target_pct=8.0,
            stop_loss_pct=8.0,
            max_hold_hours=24,
            max_open_trades=3,
            paper_trade=True,
            min_signal_hold_minutes=0,
        )

        trader._cached_price = 49_800.0
        trader._price_refreshed = 1e9
        trader.tick({"trained": True, "gated": False, "signal": "BEARISH", "snapshot_id": 778})

        self.assertEqual(len(store.get_open_trades()), 1)
        history = store.trade_history(limit=1)
        self.assertEqual(history[0]["status"], "open")

    def test_bearish_signal_closes_after_min_hold_elapsed(self) -> None:
        store = self._store()
        trade_id = store.open_trade(
            entry_price=50_000.0,
            quantity_btc=0.0002,
            quote_gbp=10.0,
            fee_open=0.06,
            paper_trade=True,
        )
        old_opened_at = (datetime.now(timezone.utc) - timedelta(minutes=121)).isoformat()
        with store.connect() as conn:
            conn.execute("UPDATE trades SET opened_at = ? WHERE id = ?", (old_opened_at, trade_id))

        trader = Trader(
            client=None,
            store=store,
            trade_quote_gbp=10.0,
            profit_target_pct=8.0,
            stop_loss_pct=8.0,
            max_hold_hours=24,
            max_open_trades=3,
            paper_trade=True,
            min_signal_hold_minutes=120,
        )

        trader._cached_price = 51_000.0
        trader._price_refreshed = 1e9
        trader.tick({"trained": True, "gated": False, "signal": "BEARISH", "snapshot_id": 779})

        self.assertEqual(store.get_open_trades(), [])
        history = store.trade_history(limit=1)
        self.assertEqual(history[0]["close_reason"], "signal_bearish")

    def test_cap_rotation_closes_profitable_trade_and_reopens(self) -> None:
        store = self._store()
        store.open_trade(
            entry_price=50_000.0,
            quantity_btc=0.0002,
            quote_gbp=10.0,
            fee_open=0.06,
            paper_trade=True,
        )
        store.open_trade(
            entry_price=51_000.0,
            quantity_btc=0.00019,
            quote_gbp=10.0,
            fee_open=0.06,
            paper_trade=True,
        )
        trader = Trader(
            client=None,
            store=store,
            trade_quote_gbp=10.0,
            profit_target_pct=8.0,
            stop_loss_pct=8.0,
            max_hold_hours=24,
            max_open_trades=2,
            paper_trade=True,
            min_signal_hold_minutes=120,
        )

        trader._cached_price = 53_500.0
        trader._price_refreshed = 1e9
        trader.tick({"trained": True, "gated": False, "signal": "BULLISH", "snapshot_id": 900})

        open_trades = store.get_open_trades()
        self.assertEqual(len(open_trades), 2)
        self.assertTrue(any(trade["opened_snapshot_id"] == 900 for trade in open_trades))
        recent = store.trade_history(limit=5)
        self.assertTrue(any(trade["close_reason"] == "rotation_take_profit" for trade in recent))

    def test_cap_rotation_skips_when_no_profitable_trade(self) -> None:
        store = self._store()
        store.open_trade(
            entry_price=50_000.0,
            quantity_btc=0.0002,
            quote_gbp=10.0,
            fee_open=0.06,
            paper_trade=True,
        )
        store.open_trade(
            entry_price=51_000.0,
            quantity_btc=0.00019,
            quote_gbp=10.0,
            fee_open=0.06,
            paper_trade=True,
        )
        trader = Trader(
            client=None,
            store=store,
            trade_quote_gbp=10.0,
            profit_target_pct=8.0,
            stop_loss_pct=8.0,
            max_hold_hours=24,
            max_open_trades=2,
            paper_trade=True,
            min_signal_hold_minutes=120,
        )

        trader._cached_price = 49_000.0
        trader._price_refreshed = 1e9
        trader.tick({"trained": True, "gated": False, "signal": "BULLISH", "snapshot_id": 901})

        open_trades = store.get_open_trades()
        self.assertEqual(len(open_trades), 2)
        self.assertFalse(any(trade["opened_snapshot_id"] == 901 for trade in open_trades))

    def test_virtual_balance_accounts_for_multiple_open_trades(self) -> None:
        store = self._store()
        store.open_trade(
            entry_price=50_000.0,
            quantity_btc=0.0002,
            quote_gbp=10.0,
            fee_open=0.06,
            paper_trade=True,
        )
        store.open_trade(
            entry_price=51_000.0,
            quantity_btc=0.00019,
            quote_gbp=10.0,
            fee_open=0.06,
            paper_trade=True,
        )
        trader = Trader(
            client=None,
            store=store,
            trade_quote_gbp=10.0,
            profit_target_pct=1.5,
            stop_loss_pct=2.0,
            max_hold_hours=24,
            max_open_trades=3,
            paper_trade=True,
            paper_balance_gbp=100.0,
        )

        self.assertAlmostEqual(trader.cached_balance["gbp"], 80.0)
        self.assertAlmostEqual(trader.cached_balance["btc"], 0.00039)

    def test_trader_does_not_reopen_same_snapshot_after_restart(self) -> None:
        store = self._store()
        trader_a = Trader(
            client=None,
            store=store,
            trade_quote_gbp=10.0,
            profit_target_pct=1.5,
            stop_loss_pct=2.0,
            max_hold_hours=24,
            max_open_trades=3,
            paper_trade=True,
        )
        trader_a._cached_price = 50_000.0
        trader_a._price_refreshed = 1e9
        bullish = {
            "trained": True,
            "gated": False,
            "signal": "BULLISH",
            "signal_detail": "BULLISH - persistent anomaly",
            "snapshot_id": 501,
            "proba_up": 0.68,
            "zscore": 2.2,
            "persistence": 3,
        }

        trader_a.tick(bullish)
        self.assertEqual(len(store.get_open_trades()), 1)

        trader_b = Trader(
            client=None,
            store=store,
            trade_quote_gbp=10.0,
            profit_target_pct=1.5,
            stop_loss_pct=2.0,
            max_hold_hours=24,
            max_open_trades=3,
            paper_trade=True,
        )
        trader_b._cached_price = 50_000.0
        trader_b._price_refreshed = 1e9
        trader_b.tick(bullish)

        open_trades = store.get_open_trades()
        self.assertEqual(len(open_trades), 1)
        self.assertEqual(open_trades[0]["opened_snapshot_id"], 501)


if __name__ == "__main__":
    unittest.main()
