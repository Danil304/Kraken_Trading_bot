from __future__ import annotations

import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from binance_technicals import analyze_klines
from config import load_config
from models import BinanceTechnicalSnapshot, IndicatorSnapshot
from strategy import Strategy


def make_kline(close_time_ms: int, close: float) -> list[str | int]:
    return [close_time_ms - 3_599_999, str(close), str(close), str(close), str(close), "1", close_time_ms]


class BinanceTechnicalAnalysisTests(unittest.TestCase):
    def test_ignores_open_candle(self) -> None:
        rows = [make_kline(index, 100.0 + index) for index in range(60)]
        rows.append(make_kline(1000, 9999.0))

        analysis = analyze_klines(rows, now_ms=1000)

        self.assertEqual(analysis.close, 159.0)
        self.assertEqual(analysis.candle_close_time_ms, 59)

    def test_flat_prices_produce_neutral_indicators(self) -> None:
        rows = [make_kline(index, 100.0) for index in range(60)]

        analysis = analyze_klines(rows, now_ms=1000)

        self.assertEqual(analysis.rsi, 50.0)
        self.assertEqual(analysis.score, 0.0)

    def test_requires_at_least_fifty_completed_candles(self) -> None:
        rows = [make_kline(index, 100.0 + index) for index in range(49)]

        with self.assertRaisesRegex(ValueError, "at least 50"):
            analyze_klines(rows, now_ms=50)


class CombinedStrategyTests(unittest.TestCase):
    def setUp(self) -> None:
        config = load_config(Path(__file__).with_name("config.ini"))
        self.strategy = Strategy(config)

    def test_binance_symbol_must_match_configured_market(self) -> None:
        config_path = Path(__file__).with_name("config.ini")
        config_text = config_path.read_text(encoding="utf-8").replace(
            "symbol = BTCUSDT", "symbol = ETHUSDT"
        )
        with TemporaryDirectory() as directory:
            test_config = Path(directory) / "config.ini"
            test_config.write_text(config_text, encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "must match market.pair"):
                load_config(test_config)

    @staticmethod
    def local_snapshot(crossover: str = "none") -> IndicatorSnapshot:
        if crossover == "up":
            previous_short, previous_long = 9.0, 10.0
            short, long = 11.0, 10.0
        elif crossover == "down":
            previous_short, previous_long = 11.0, 10.0
            short, long = 9.0, 10.0
        else:
            previous_short, previous_long = 11.0, 10.0
            short, long = 11.0, 10.0
        return IndicatorSnapshot(
            short_ma=short,
            long_ma=long,
            previous_short_ma=previous_short,
            previous_long_ma=previous_long,
            rsi=50.0,
            momentum_pct=1.0 if crossover != "down" else -1.0,
            ready=True,
        )

    @staticmethod
    def binance_snapshot(score_sign: int) -> BinanceTechnicalSnapshot:
        rsi = 20.0 if score_sign > 0 else 80.0 if score_sign < 0 else 50.0
        sma20 = 99.0 if score_sign > 0 else 101.0 if score_sign < 0 else 100.0
        sma50 = 98.0 if score_sign > 0 else 102.0 if score_sign < 0 else 100.0
        macd = 1.0 if score_sign > 0 else -1.0 if score_sign < 0 else 0.0
        return BinanceTechnicalSnapshot(
            close=100.0,
            candle_close_time_ms=0,
            rsi=rsi,
            sma20=sma20,
            sma50=sma50,
            macd=macd,
            macd_signal_value=0.0,
            rsi_score=score_sign,
            trend_score=score_sign,
            macd_score=score_sign,
        )

    def test_binance_consensus_can_trigger_simulated_buy(self) -> None:
        decision = self.strategy.evaluate(
            self.local_snapshot(), False, self.binance_snapshot(1)
        )

        self.assertEqual(decision.signal, "BUY")

    def test_lowered_threshold_allows_mixed_bullish_binance_score_to_buy(self) -> None:
        mixed_bullish = replace(
            self.binance_snapshot(1),
            rsi_score=1,
            trend_score=1,
            macd_score=0,
        )

        decision = self.strategy.evaluate(
            self.local_snapshot(), False, mixed_bullish
        )

        self.assertGreater(self.strategy.config.buy_score_threshold, 0)
        self.assertLess(self.strategy.config.buy_score_threshold, 0.5)
        self.assertEqual(decision.signal, "BUY")

    def test_existing_position_does_not_prevent_opening_another_available_slot(self) -> None:
        decision = self.strategy.evaluate(
            self.local_snapshot(), True, self.binance_snapshot(1), True
        )

        self.assertEqual(decision.signal, "BUY")

    def test_position_limit_prevents_an_additional_buy(self) -> None:
        decision = self.strategy.evaluate(
            self.local_snapshot(), True, self.binance_snapshot(1), False
        )

        self.assertEqual(decision.signal, "HOLD")
        self.assertTrue(any("Maximum open simulated positions" in reason for reason in decision.reasons))

    def test_conflicting_sources_cancel_to_hold(self) -> None:
        decision = self.strategy.evaluate(
            self.local_snapshot("up"), False, self.binance_snapshot(-1)
        )

        self.assertEqual(decision.signal, "HOLD")

    def test_confirmed_local_crossover_still_triggers_with_neutral_binance(self) -> None:
        decision = self.strategy.evaluate(
            self.local_snapshot("up"), False, self.binance_snapshot(0)
        )

        self.assertEqual(decision.signal, "BUY")

    def test_missing_binance_data_fails_closed_even_with_local_buy(self) -> None:
        decision = self.strategy.evaluate(self.local_snapshot("up"), False, None)

        self.assertEqual(decision.signal, "HOLD")

    def test_binance_sell_requires_an_open_simulated_position(self) -> None:
        local = self.local_snapshot()
        bearish = self.binance_snapshot(-1)

        self.assertEqual(self.strategy.evaluate(local, True, bearish).signal, "SELL")
        self.assertEqual(self.strategy.evaluate(local, False, bearish).signal, "HOLD")

    def test_lowered_sell_threshold_allows_mixed_bearish_score(self) -> None:
        mixed_bearish = replace(
            self.binance_snapshot(-1),
            rsi_score=-1,
            trend_score=-1,
            macd_score=0,
        )

        decision = self.strategy.evaluate(
            self.local_snapshot(), True, mixed_bearish
        )

        self.assertGreater(self.strategy.config.sell_score_threshold, 0)
        self.assertLess(self.strategy.config.sell_score_threshold, 0.5)
        self.assertEqual(decision.signal, "SELL")


if __name__ == "__main__":
    unittest.main()
