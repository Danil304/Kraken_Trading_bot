from __future__ import annotations

import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from config import load_config
from live_trading import LiveTrading
from models import StrategyDecision


class FakeKrakenClient:
    def __init__(self, available_quote: str = "1000") -> None:
        self.balances = {
            "USDT": {
                "balance": available_quote,
                "credit": "0",
                "credit_used": "0",
                "hold_trade": "0",
            }
        }
        self.order = {
            "status": "closed",
            "vol_exec": "0.001",
            "cost": "25",
            "fee": "0.0625",
            "price": "25000",
        }
        self.submitted: tuple[str, float, bool] | None = None

    def get_extended_balances(self) -> dict[str, dict[str, str]]:
        return self.balances

    def add_market_order(
        self,
        pair: str,
        side: str,
        volume: float,
        userref: int,
        volume_in_quote: bool = False,
    ) -> str:
        self.submitted = (side, volume, volume_in_quote)
        return "test-order"

    def get_orders(
        self, txid: str | None = None, userref: int | None = None
    ) -> dict[str, dict[str, str]]:
        return {"test-order": self.order}


class LiveTradingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(Path(__file__).with_name("config.ini"))
        self.timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def test_config_exposes_live_position_bounds(self) -> None:
        self.assertEqual(self.config.min_position_usdt, 10.0)
        self.assertEqual(self.config.max_position_usdt, 100.0)

    def make_trader(
        self, directory: str, available_quote: str = "1000"
    ) -> tuple[LiveTrading, FakeKrakenClient]:
        client = FakeKrakenClient(available_quote)
        trader = LiveTrading(
            self.config, client, Path(directory) / "live_state.json"
        )
        return trader, client

    def test_live_buy_is_capped_and_recorded_only_after_exchange_fill(self) -> None:
        with TemporaryDirectory() as directory:
            trader, client = self.make_trader(directory)

            order_id = trader.execute("BUY", 25_000, self.timestamp, 1234)

            self.assertEqual(order_id, "test-order")
            self.assertEqual(client.submitted, ("buy", 100.0, True))
            self.assertEqual(trader.positions, [])
            result = trader.poll_pending_order()

            self.assertIn("REAL BUY filled", result or "")
            self.assertEqual(trader.position_count, 1)
            self.assertAlmostEqual(trader.positions[0]["entry_cost"], 25.0625)
            self.assertEqual(trader.state["last_entry_candle_time_ms"], 1234)

    def test_live_buy_raises_small_target_to_minimum_when_funds_allow(self) -> None:
        with TemporaryDirectory() as directory:
            trader, client = self.make_trader(directory, "20")

            trader.execute("BUY", 25_000, self.timestamp, 1234)

            self.assertEqual(client.submitted, ("buy", 10.0, True))

    def test_live_buy_skips_when_available_balance_cannot_fund_minimum(self) -> None:
        with TemporaryDirectory() as directory:
            trader, client = self.make_trader(directory, "9")

            with self.assertRaisesRegex(RuntimeError, "cannot fund the minimum"):
                trader.execute("BUY", 25_000, self.timestamp, 1234)

            self.assertIsNone(client.submitted)
            self.assertFalse(trader.has_pending_order)

    def test_live_buy_is_blocked_when_three_open_positions_are_losing(self) -> None:
        with TemporaryDirectory() as directory:
            trader, client = self.make_trader(directory)
            trader.state["positions"] = [
                {
                    "position_id": position_id,
                    "amount": 1.0,
                    "entry_cost": 100.0,
                }
                for position_id in range(1, 4)
            ]

            with self.assertRaisesRegex(RuntimeError, "losing-position limit"):
                trader.execute("BUY", 99.0, self.timestamp, 1234)

            self.assertIsNone(client.submitted)
            self.assertFalse(trader.has_pending_order)

    def test_live_fourth_position_requires_all_existing_positions_positive(self) -> None:
        with TemporaryDirectory() as directory:
            trader, client = self.make_trader(directory)
            trader.state["positions"] = [
                {
                    "position_id": position_id,
                    "amount": 1.0,
                    "entry_cost": entry_cost,
                }
                for position_id, entry_cost in enumerate((100.0, 102.0, 104.0), 1)
            ]

            with self.assertRaisesRegex(RuntimeError, "losing-position limit"):
                trader.execute("BUY", 103.0, self.timestamp, 1234)

            self.assertIsNone(client.submitted)
            order_id = trader.execute("BUY", 105.0, self.timestamp, 1234)

            self.assertEqual(order_id, "test-order")
            self.assertEqual(client.submitted, ("buy", 100.0, True))

    def test_pending_order_is_recovered_by_userref_without_resubmitting(self) -> None:
        with TemporaryDirectory() as directory:
            trader, client = self.make_trader(directory)
            trader.execute("BUY", 25_000, self.timestamp, 1234)
            pending = trader.state["pending_order"]
            pending["txid"] = None
            trader.save()

            with patch.object(client, "get_orders", return_value={"test-order": client.order}) as query:
                result = trader.poll_pending_order()

            self.assertIn("REAL BUY filled", result or "")
            query.assert_called_once_with(txid=None, userref=pending["userref"])
            self.assertEqual(trader.position_count, 1)

    def test_take_profit_submits_sell_and_records_exchange_realized_pnl(self) -> None:
        with TemporaryDirectory() as directory:
            trader, client = self.make_trader(directory)
            trader.execute("BUY", 25_000, self.timestamp, 1234)
            trader.poll_pending_order()

            decision = trader.apply_exit_policy(
                StrategyDecision("HOLD", ("no entry signal",)), 26_000
            )
            self.assertEqual(decision.signal, "SELL")

            client.order = {
                "status": "closed",
                "vol_exec": "0.001",
                "cost": "26",
                "fee": "0.065",
                "price": "26000",
            }
            trader.execute("SELL", 26_000, self.timestamp)
            trader._next_poll_at = 0
            result = trader.poll_pending_order()

            self.assertIn("realized P/L +0.8725", result or "")
            self.assertEqual(trader.position_count, 0)
            self.assertAlmostEqual(trader.state["closed_trades"][0]["pnl"], 0.8725)


if __name__ == "__main__":
    unittest.main()
