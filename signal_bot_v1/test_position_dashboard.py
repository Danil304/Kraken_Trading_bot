from __future__ import annotations

import unittest
from pathlib import Path

from config import load_config
from position_dashboard import PositionDashboard, build_dashboard_snapshot


class PositionDashboardSnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(Path(__file__).with_name("config.ini"))

    def test_snapshot_includes_open_pnl_and_closed_trade_statistics(self) -> None:
        state = {
            "initial_balance": 200.0,
            "balance": 170.0,
            "positions": [{
                "position_id": 2,
                "amount": 0.001,
                "entry_price": 25_000.0,
                "entry_cost": 25.1,
                "entry_timestamp": "2026-12-28T12:00:00+00:00",
            }],
            "closed_trades": [
                {
                    "position_id": 1,
                    "amount": 0.001,
                    "entry_price": 20_000.0,
                    "exit_price": 20_500.0,
                    "entry_cost": 20.1,
                    "entry_timestamp": "2026-12-28T10:00:00+00:00",
                    "exit_timestamp": "2026-12-28T11:00:00+00:00",
                    "pnl": 0.3,
                },
                {
                    "position_id": 3,
                    "amount": 0.001,
                    "entry_price": 22_000.0,
                    "exit_price": 21_500.0,
                    "entry_cost": 22.1,
                    "entry_timestamp": "2026-12-28T08:00:00+00:00",
                    "exit_timestamp": "2026-12-28T09:00:00+00:00",
                    "pnl": -0.6,
                },
            ],
        }

        snapshot = build_dashboard_snapshot(
            self.config,
            "simulation",
            state,
            current_price=25_500.0,
            price_timestamp_ms=1798466400000,
            connection="connected",
        )

        self.assertEqual(snapshot["open_positions"][0]["id"], 2)
        self.assertAlmostEqual(
            snapshot["open_positions"][0]["pnl"],
            0.33625,
        )
        self.assertEqual(snapshot["closed_positions"][0]["id"], 3)
        self.assertEqual(snapshot["metrics"][3], ("Trades", "2"))
        self.assertEqual(snapshot["metrics"][4], ("Winning trades", "1"))
        self.assertEqual(snapshot["metrics"][5], ("Losing trades", "1"))
        self.assertEqual(snapshot["metrics"][6], ("Win rate", "50.0%"))
        self.assertEqual(snapshot["metrics"][7], ("Best trade", "+0.30 USDT"))
        self.assertEqual(snapshot["metrics"][8], ("Worst trade", "-0.60 USDT"))

    def test_live_snapshot_marks_open_pnl_and_uses_available_quote_balance(self) -> None:
        snapshot = build_dashboard_snapshot(
            self.config,
            "real",
            {
                "positions": [{
                    "position_id": 1,
                    "amount": 0.001,
                    "entry_price": 25_000.0,
                    "entry_cost": 25.1,
                    "entry_timestamp": "2026-12-28T12:00:00+00:00",
                }],
                "closed_trades": [],
            },
            current_price=26_000.0,
            price_timestamp_ms=None,
            connection="connected",
            balances={
                "USDT": {
                    "balance": "100",
                    "credit": "0",
                    "credit_used": "0",
                    "hold_trade": "10",
                }
            },
        )

        self.assertEqual(snapshot["metrics"][0], ("Available funds", "90.00 USDT"))
        self.assertEqual(snapshot["metrics"][2], ("Total P/L", "+0.84 USDT"))
        self.assertEqual(snapshot["open_positions"][0]["status"], "OPEN")

    def test_trade_statistics_use_actual_state_and_do_not_invent_extremes(self) -> None:
        snapshot = build_dashboard_snapshot(
            self.config,
            "simulation",
            {
                "initial_balance": 200.2,
                "balance": 200.2,
                "positions": [],
                "closed_trades": [],
            },
            current_price=None,
            price_timestamp_ms=None,
            connection="connecting",
        )

        self.assertEqual(snapshot["metrics"][3], ("Trades", "0"))
        self.assertEqual(snapshot["metrics"][4], ("Winning trades", "0"))
        self.assertEqual(snapshot["metrics"][5], ("Losing trades", "0"))
        self.assertEqual(snapshot["metrics"][6], ("Win rate", "0.0%"))
        self.assertEqual(snapshot["metrics"][7], ("Best trade", "-"))
        self.assertEqual(snapshot["metrics"][8], ("Worst trade", "-"))

    def test_gui_alive_counter_wraps_at_one_billion(self) -> None:
        self.assertEqual(PositionDashboard._next_counter_value(0), 1)
        self.assertEqual(
            PositionDashboard._next_counter_value(999_999_999),
            1_000_000_000,
        )
        self.assertEqual(
            PositionDashboard._next_counter_value(1_000_000_000),
            0,
        )


if __name__ == "__main__":
    unittest.main()
