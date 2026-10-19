from __future__ import annotations

import unittest
from datetime import datetime, timezone
from pathlib import Path

from config import load_config
from models import StrategyDecision
from simulation import Simulation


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
        self.assertAlmostEqual(result["amount"] * result["price"], 50.0)
        self.assertAlmostEqual(result["fee"], 0.05)
        self.assertAlmostEqual(self.simulation.state["balance"], 149.95)

    def test_take_profit_uses_net_return_after_both_fee_estimates(self) -> None:
        self.simulation.execute("BUY", 100.0, self.timestamp)
        position = self.simulation.state["position"]
        target_price = (
            position["entry_cost"] * (1 + self.config.take_profit_pct / 100)
            / (position["amount"] * (1 - self.config.fee_rate))
        )

        decision = self.simulation.apply_exit_policy(
            StrategyDecision("HOLD", ("no entry signal",)), target_price
        )

        self.assertEqual(decision.signal, "SELL")
        self.assertIn("Take-profit target reached", decision.reasons[0])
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
        position = self.simulation.state["position"]
        stop_price = (
            position["entry_cost"] * (1 - self.config.stop_loss_pct / 100)
            / (position["amount"] * (1 - self.config.fee_rate))
        )

        decision = self.simulation.apply_exit_policy(
            StrategyDecision("HOLD", ("no entry signal",)), stop_price
        )

        self.assertEqual(decision.signal, "SELL")
        self.assertIn("Stop-loss triggered", decision.reasons[0])
        self.assertAlmostEqual(
            self.simulation.net_return_pct(stop_price), -self.config.stop_loss_pct
        )

    def test_stop_loss_closes_even_when_bearish_signal_would_be_ignored(self) -> None:
        self.simulation.execute("BUY", 100.0, self.timestamp)

        decision = self.simulation.apply_exit_policy(
            StrategyDecision("SELL", ("bearish signal",)), 96.0
        )

        self.assertEqual(decision.signal, "SELL")
        self.assertIn("Stop-loss triggered", decision.reasons[0])


if __name__ == "__main__":
    unittest.main()
