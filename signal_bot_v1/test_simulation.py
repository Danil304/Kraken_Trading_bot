from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from config import load_config
from models import StrategyDecision
from simulation import Simulation
from state import StateStore


class SimulationPositionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(Path(__file__).with_name("config.ini"))
        self.simulation = Simulation(
            self.config,
            {
                "initial_balance": self.config.initial_balance,
                "balance": self.config.initial_balance,
                "position": None,
                "closed_trades": [],
            },
        )
        self.timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def test_buy_uses_configured_usdt_notional(self) -> None:
        result = self.simulation.execute("BUY", 100.0, self.timestamp)

        self.assertIsNotNone(result)
        assert result is not None
        self.assertAlmostEqual(result["amount"] * result["price"], 50.05)
        self.assertAlmostEqual(result["fee"], 0.125125)
        self.assertAlmostEqual(result["allocation_usdt"], 50.175125)
        self.assertAlmostEqual(self.simulation.state["balance"], 150.024875)
        self.assertAlmostEqual(self.config.fee_rate, 0.0025)
        self.assertAlmostEqual(50.0 * self.config.fee_rate, 0.125)

    def test_buy_allocation_grows_with_wallet_equity(self) -> None:
        state = {
            "initial_balance": self.config.initial_balance,
            "balance": 202.20,
            "positions": [],
            "closed_trades": [],
        }
        simulation = Simulation(self.config, state)

        result = simulation.execute("BUY", 100.0, self.timestamp)

        self.assertIsNotNone(result)
        assert result is not None
        self.assertAlmostEqual(result["notional_usdt"], 50.55)
        self.assertAlmostEqual(result["fee"], 0.126375)
        self.assertAlmostEqual(result["allocation_usdt"], 50.676375)
        self.assertAlmostEqual(simulation.state["balance"], 151.523625)

    def test_take_profit_uses_net_return_after_both_fee_estimates(self) -> None:
        self.simulation.execute("BUY", 100.0, self.timestamp)
        position = self.simulation.positions[0]
        target_price = (
            position["entry_cost"] * (1 + self.config.take_profit_pct / 100)
            / (position["amount"] * (1 - self.config.fee_rate))
        )

        decision = self.simulation.apply_exit_policy(
            StrategyDecision("HOLD", ("no entry signal",)), target_price
        )

        self.assertEqual(decision.signal, "SELL")
        self.assertIn("take-profit reached", decision.reasons[0])
        self.assertAlmostEqual(
            self.simulation.net_return_pct(target_price), self.config.take_profit_pct
        )

    def test_bearish_signal_is_held_until_take_profit(self) -> None:
        self.simulation.execute("BUY", 100.0, self.timestamp)

        decision = self.simulation.apply_exit_policy(
            StrategyDecision("SELL", ("bearish signal",)), 100.0
        )

        self.assertEqual(decision.signal, "HOLD")
        self.assertTrue(any("ignored" in reason for reason in decision.reasons))
        self.assertTrue(self.simulation.has_position)

    def test_stop_loss_sells_at_configured_net_loss(self) -> None:
        self.simulation.execute("BUY", 100.0, self.timestamp)
        position = self.simulation.positions[0]
        stop_price = (
            position["entry_cost"] * (1 - self.config.stop_loss_pct / 100)
            / (position["amount"] * (1 - self.config.fee_rate))
        )

        decision = self.simulation.apply_exit_policy(
            StrategyDecision("HOLD", ("no entry signal",)), stop_price
        )

        self.assertEqual(decision.signal, "SELL")
        self.assertIn("stop-loss triggered", decision.reasons[0])
        self.assertAlmostEqual(
            self.simulation.net_return_pct(stop_price), -self.config.stop_loss_pct
        )

    def test_stop_loss_closes_even_when_bearish_signal_would_be_ignored(self) -> None:
        self.simulation.execute("BUY", 100.0, self.timestamp)

        decision = self.simulation.apply_exit_policy(
            StrategyDecision("SELL", ("bearish signal",)), 96.0
        )

        self.assertEqual(decision.signal, "SELL")
        self.assertIn("stop-loss triggered", decision.reasons[0])

    def test_opens_four_independent_positions_and_rejects_a_fifth(self) -> None:
        for price in (100.0, 101.0, 102.0, 103.0):
            result = self.simulation.execute("BUY", price, self.timestamp)
            self.assertIsNotNone(result)
            self.assertTrue(result["ok"])

        result = self.simulation.execute("BUY", 104.0, self.timestamp)

        self.assertEqual(self.simulation.position_count, 4)
        self.assertFalse(self.simulation.can_open_position)
        self.assertIsNotNone(result)
        self.assertFalse(result["ok"])
        self.assertEqual(
            [position["position_id"] for position in self.simulation.positions],
            [1, 2, 3, 4],
        )

    def test_does_not_open_fourth_position_when_three_are_losing(self) -> None:
        for _ in range(3):
            result = self.simulation.execute("BUY", 100.0, self.timestamp)
            self.assertIsNotNone(result)
            self.assertTrue(result["ok"])

        self.assertFalse(self.simulation.can_open_position_at(99.0))
        result = self.simulation.execute("BUY", 99.0, self.timestamp)

        self.assertIsNotNone(result)
        self.assertFalse(result["ok"])
        self.assertEqual(self.simulation.position_count, 3)

    def test_fourth_position_requires_all_existing_positions_to_be_positive(self) -> None:
        for price in (100.0, 102.0, 104.0):
            result = self.simulation.execute("BUY", price, self.timestamp)
            self.assertIsNotNone(result)
            self.assertTrue(result["ok"])

        self.assertFalse(self.simulation.can_open_position_at(103.0))
        self.assertTrue(self.simulation.can_open_position_at(105.0))
        result = self.simulation.execute("BUY", 105.0, self.timestamp)

        self.assertIsNotNone(result)
        self.assertTrue(result["ok"])
        self.assertEqual(self.simulation.position_count, 4)

    def test_exits_only_positions_that_reach_their_own_target(self) -> None:
        self.simulation.execute("BUY", 100.0, self.timestamp)
        self.simulation.execute("BUY", 104.0, self.timestamp)

        decision = self.simulation.apply_exit_policy(
            StrategyDecision("HOLD", ("no entry signal",)), 101.6
        )
        result = self.simulation.execute("SELL", 101.6, self.timestamp)

        self.assertEqual(decision.signal, "SELL")
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual([trade["position_id"] for trade in result["trades"]], [1])
        self.assertEqual(self.simulation.position_count, 1)
        self.assertEqual(self.simulation.positions[0]["position_id"], 2)

    def test_only_one_successful_entry_per_completed_candle(self) -> None:
        self.assertTrue(self.simulation.entry_allowed_on_candle(1234))
        self.simulation.execute("BUY", 100.0, self.timestamp)
        self.simulation.record_entry_candle(1234)

        self.assertFalse(self.simulation.entry_allowed_on_candle(1234))
        self.assertTrue(self.simulation.entry_allowed_on_candle(1235))
        restarted = Simulation(self.config, dict(self.simulation.state))
        self.assertFalse(restarted.entry_allowed_on_candle(1234))

    def test_legacy_single_position_and_balance_migrate_without_losing_state(self) -> None:
        legacy_position = {
            "amount": 0.0005,
            "entry_price": 100000.0,
            "entry_cost": 50.05,
            "entry_fee": 0.05,
            "entry_timestamp": self.timestamp.isoformat(),
        }
        legacy_state = {
            "version": 1,
            "initial_balance": 200.0,
            "balance": 149.95,
            "position": legacy_position,
            "closed_trades": [{"pnl": 1.0}],
        }

        migrated = Simulation(self.config, legacy_state)

        self.assertEqual(migrated.position_count, 1)
        self.assertEqual(migrated.positions[0]["position_id"], 1)
        self.assertAlmostEqual(migrated.state["balance"], 150.15)
        self.assertAlmostEqual(migrated.state["initial_balance"], 200.20)
        self.assertAlmostEqual(migrated.migrated_initial_balance_delta, 0.20)
        self.assertEqual(len(migrated.state["closed_trades"]), 1)
        self.assertNotIn("position", migrated.state)

    def test_state_store_migrates_legacy_position_and_preserves_trades(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "simulation_state.json"
            path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "initial_balance": 200.0,
                        "balance": 149.95,
                        "position": {"amount": 0.5, "entry_price": 100.0},
                        "closed_trades": [{"pnl": 2.0}],
                        "samples": [],
                        "trade_ids": [],
                    }
                ),
                encoding="utf-8",
            )

            store = StateStore(path, self.config.initial_balance)

        self.assertEqual(store.data["version"], 2)
        self.assertEqual(store.data["positions"], [{"amount": 0.5, "entry_price": 100.0}])
        self.assertIsNone(store.data["last_entry_candle_time_ms"])
        self.assertEqual(store.data["closed_trades"], [{"pnl": 2.0}])


if __name__ == "__main__":
    unittest.main()
