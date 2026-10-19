from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MarketTrade:
    price: float
    timestamp_ms: int
    trade_id: str
    is_snapshot: bool = False


@dataclass(frozen=True)
class IndicatorSnapshot:
    short_ma: float | None
    long_ma: float | None
    previous_short_ma: float | None
    previous_long_ma: float | None
    rsi: float | None
    momentum_pct: float | None
    ready: bool


@dataclass(frozen=True)
class BinanceTechnicalSnapshot:
    close: float
    candle_close_time_ms: int
    rsi: float
    sma20: float
    sma50: float
    macd: float
    macd_signal_value: float
    rsi_score: int
    trend_score: int
    macd_score: int

    @property
    def score(self) -> float:
        return (self.rsi_score + self.trend_score + self.macd_score) / 3.0


@dataclass(frozen=True)
class StrategyDecision:
    signal: str
    reasons: tuple[str, ...]
