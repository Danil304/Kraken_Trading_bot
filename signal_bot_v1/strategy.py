from __future__ import annotations

from datetime import datetime, timezone

from config import BotConfig
from models import BinanceTechnicalSnapshot, IndicatorSnapshot, StrategyDecision


class Strategy:
    """Scores the local crossover strategy and Binance technical indicators."""

    LOCAL_WEIGHT = 0.5
    BINANCE_WEIGHT = 0.5

    def __init__(self, config: BotConfig) -> None:
        self.config = config

    def evaluate(
        self,
        values: IndicatorSnapshot,
        has_position: bool,
        binance: BinanceTechnicalSnapshot | None = None,
        can_open_position: bool | None = None,
    ) -> StrategyDecision:
        if can_open_position is None:
            can_open_position = not has_position
        local_decision = self._evaluate_local(values, has_position)
        if binance is None:
            return StrategyDecision("HOLD", (
                "Binance technical analysis is unavailable; combined score cannot be calculated, so no simulated trade is allowed.",
                *local_decision.reasons,
            ))

        local_score = 1.0 if local_decision.signal == "BUY" else -1.0 if local_decision.signal == "SELL" else 0.0
        combined_score = self.LOCAL_WEIGHT * local_score + self.BINANCE_WEIGHT * binance.score
        candle_time = datetime.fromtimestamp(
            binance.candle_close_time_ms / 1000,
            tz=timezone.utc,
        ).isoformat()
        reasons = (
            f"Combined score {combined_score:+.3f} "
            f"(local={local_score:+.1f} x {self.LOCAL_WEIGHT:.2f}, "
            f"Binance={binance.score:+.3f} x {self.BINANCE_WEIGHT:.2f}); "
            f"BUY threshold=+{self.config.buy_score_threshold:.2f}, "
            f"SELL threshold=-{self.config.sell_score_threshold:.2f}.",
            f"Binance completed candle {candle_time}: RSI={binance.rsi:.2f} "
            f"(score {binance.rsi_score:+d}), trend={binance.trend_score:+d} "
            f"(close {binance.close:.8f}, SMA20 {binance.sma20:.8f}, "
            f"SMA50 {binance.sma50:.8f}), MACD={binance.macd:.8f} vs "
            f"signal {binance.macd_signal_value:.8f} "
            f"(score {binance.macd_score:+d}).",
            *local_decision.reasons,
        )

        if can_open_position and combined_score >= self.config.buy_score_threshold:
            return StrategyDecision("BUY", reasons)
        if has_position and combined_score <= -self.config.sell_score_threshold:
            return StrategyDecision("SELL", reasons)
        if not can_open_position:
            return StrategyDecision(
                "HOLD",
                (*reasons, f"Maximum open simulated positions reached ({self.config.max_open_positions})."),
            )
        return StrategyDecision("HOLD", reasons)

    def _evaluate_local(self, values: IndicatorSnapshot, has_position: bool) -> StrategyDecision:
        if not values.ready:
            return StrategyDecision("HOLD", ("Waiting for enough price samples to calculate all indicators.",))

        assert values.short_ma is not None and values.long_ma is not None
        assert values.previous_short_ma is not None and values.previous_long_ma is not None
        assert values.rsi is not None and values.momentum_pct is not None

        crossed_up = values.previous_short_ma <= values.previous_long_ma and values.short_ma > values.long_ma
        crossed_down = values.previous_short_ma >= values.previous_long_ma and values.short_ma < values.long_ma
        positive_momentum = values.momentum_pct > 0
        negative_momentum = values.momentum_pct < 0

        if not has_position and crossed_up:
            confirmations = []
            if values.rsi < self.config.rsi_overbought:
                confirmations.append(f"RSI {values.rsi:.1f} is below overbought threshold {self.config.rsi_overbought:.1f}.")
            if positive_momentum:
                confirmations.append(f"Momentum is positive ({values.momentum_pct:+.3f}%).")
            if len(confirmations) == 2:
                return StrategyDecision("BUY", (
                    f"Short MA crossed above long MA ({values.short_ma:.8f} > {values.long_ma:.8f}).",
                    *confirmations,
                ))
            return StrategyDecision("HOLD", ("Bullish MA crossover lacked confirmation: " + "; ".join(
                ["RSI is overbought" if values.rsi >= self.config.rsi_overbought else "", "momentum is not positive" if not positive_momentum else ""]
            ).strip("; ") + ".",))

        if has_position and crossed_down:
            confirmations = []
            if values.rsi > self.config.rsi_oversold:
                confirmations.append(f"RSI {values.rsi:.1f} is above oversold threshold {self.config.rsi_oversold:.1f}.")
            if negative_momentum:
                confirmations.append(f"Momentum is negative ({values.momentum_pct:+.3f}%).")
            if len(confirmations) == 2:
                return StrategyDecision("SELL", (
                    f"Short MA crossed below long MA ({values.short_ma:.8f} < {values.long_ma:.8f}).",
                    *confirmations,
                ))
            return StrategyDecision("HOLD", ("Bearish MA crossover lacked confirmation: " + "; ".join(
                ["RSI is oversold" if values.rsi <= self.config.rsi_oversold else "", "momentum is not negative" if not negative_momentum else ""]
            ).strip("; ") + ".",))

        state = "long position is open" if has_position else "no open position"
        trend = "short MA is above long MA" if values.short_ma > values.long_ma else "short MA is below or equal to long MA"
        return StrategyDecision("HOLD", (f"No new crossover; {trend}, {state}.",))
