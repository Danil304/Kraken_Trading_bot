from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from config import load_config
from main import log_simulated_wallet, required_indicator_samples
from simulation import Simulation
from statistics import Statistics
from telemetry import SignalLogger


class StatusReportingTests(unittest.TestCase):
    def test_indicator_readiness_sample_count_accounts_for_previous_sma(self) -> None:
        config = load_config(Path(__file__).with_name("config.ini"))

        self.assertEqual(required_indicator_samples(config), 31)
        self.assertEqual(config.status_interval_minutes, 20)

    def test_wallet_report_includes_mark_to_market_and_open_position_pnl(self) -> None:
        config = load_config(Path(__file__).with_name("config.ini"))
        simulation = Simulation(
            config,
            {
                "initial_balance": config.initial_balance,
                "balance": config.initial_balance,
                "position": None,
                "closed_trades": [],
            },
        )
        simulation.execute("BUY", 100.0, datetime(2026, 1, 1, tzinfo=timezone.utc))

        with tempfile.TemporaryDirectory() as temporary_directory:
            logger = SignalLogger(Path(temporary_directory))
            try:
                log_simulated_wallet(logger, Statistics(), simulation, 101.0)

                report = logger.session_log_path.read_text(encoding="utf-8")
                self.assertIn("equity 200.45 USDT", report)
                self.assertIn("total P/L +0.45 USDT", report)
                self.assertIn("net unrealized P/L +0.40 USDT", report)
            finally:
                for handler in list(logger.logger.handlers):
                    handler.close()
                    logger.logger.removeHandler(handler)


if __name__ == "__main__":
    unittest.main()
