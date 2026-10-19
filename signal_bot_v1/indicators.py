from __future__ import annotations

from config import BotConfig
from models import IndicatorSnapshot


class Indicators:
    """Pure calculations over observed trade prices; no network or account access."""

    def __init__(self, config: BotConfig) -> None:
        self.config = config

    @staticmethod
    def _sma(values: list[float], period: int) -> float | None:
        if len(values) < period:
            return None
        return sum(values[-period:]) / period

    @staticmethod
    def _rsi(values: list[float], period: int) -> float | None:
        if len(values) <= period:
            return None
        changes = [values[index] - values[index - 1] for index in range(len(values) - period, len(values))]
        gains = sum(max(change, 0.0) for change in changes) / period
        losses = sum(max(-change, 0.0) for change in changes) / period
        if losses == 0:
            return 50.0 if gains == 0 else 100.0
        relative_strength = gains / losses
        return 100.0 - (100.0 / (1.0 + relative_strength))

    def calculate(self, prices: list[float]) -> IndicatorSnapshot:
        short_ma = self._sma(prices, self.config.short_ma)
        long_ma = self._sma(prices, self.config.long_ma)
        previous_short_ma = self._sma(prices[:-1], self.config.short_ma)
        previous_long_ma = self._sma(prices[:-1], self.config.long_ma)
        rsi = self._rsi(prices, self.config.rsi_period)
        momentum_pct = None
        if len(prices) > self.config.momentum_period:
            old_price = prices[-self.config.momentum_period - 1]
            if old_price > 0:
                momentum_pct = (prices[-1] / old_price - 1.0) * 100.0
        ready = all(value is not None for value in (
            short_ma, long_ma, previous_short_ma, previous_long_ma, rsi, momentum_pct
        ))
        return IndicatorSnapshot(
            short_ma=short_ma,
            long_ma=long_ma,
            previous_short_ma=previous_short_ma,
            previous_long_ma=previous_long_ma,
            rsi=rsi,
            momentum_pct=momentum_pct,
            ready=ready,
        )
