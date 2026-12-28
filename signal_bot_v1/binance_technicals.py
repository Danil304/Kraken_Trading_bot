from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from config import BotConfig
from models import BinanceTechnicalSnapshot


BINANCE_KLINES_URL = "https://data-api.binance.vision/api/v3/klines"
KLINE_LIMIT = 200
MINIMUM_CLOSED_CANDLES = 50
REQUEST_TIMEOUT_SECONDS = 15


def _ema(values: list[float], span: int) -> list[float]:
    alpha = 2.0 / (span + 1.0)
    result = [values[0]]
    for value in values[1:]:
        result.append(alpha * value + (1.0 - alpha) * result[-1])
    return result


def _rsi(values: list[float], period: int = 14) -> float:
    changes = [values[index] - values[index - 1] for index in range(1, len(values))]
    if len(changes) < period:
        raise ValueError(f"At least {period + 1} closes are required to calculate RSI")

    gains = [max(change, 0.0) for change in changes]
    losses = [max(-change, 0.0) for change in changes]
    average_gain = gains[0]
    average_loss = losses[0]
    for gain, loss in zip(gains[1:], losses[1:]):
        average_gain = ((period - 1) * average_gain + gain) / period
        average_loss = ((period - 1) * average_loss + loss) / period

    if average_loss == 0:
        return 50.0 if average_gain == 0 else 100.0
    relative_strength = average_gain / average_loss
    return 100.0 - (100.0 / (1.0 + relative_strength))


def analyze_klines(
    payload: object,
    now_ms: int | None = None,
) -> BinanceTechnicalSnapshot:
    if not isinstance(payload, list):
        raise ValueError("Binance klines response must be a JSON array")

    current_time_ms = int(time.time() * 1000) if now_ms is None else now_ms
    candles: list[tuple[int, float]] = []
    for row in payload:
        if not isinstance(row, list) or len(row) < 7:
            raise ValueError("Binance returned a malformed kline row")
        try:
            close_time_ms = int(row[6])
            close = float(row[4])
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Binance returned an invalid kline close or close time") from exc
        if not math.isfinite(close) or close <= 0 or close_time_ms < 0:
            raise ValueError("Binance returned a non-positive close or invalid close time")
        if close_time_ms < current_time_ms:
            candles.append((close_time_ms, close))

    if len(candles) < MINIMUM_CLOSED_CANDLES:
        raise ValueError(
            f"Binance returned {len(candles)} completed candles; "
            f"at least {MINIMUM_CLOSED_CANDLES} are required"
        )
    if any(later[0] <= earlier[0] for earlier, later in zip(candles, candles[1:])):
        raise ValueError("Binance kline close times are not strictly increasing")

    closes = [close for _, close in candles]
    sma20 = sum(closes[-20:]) / 20
    sma50 = sum(closes[-50:]) / 50
    rsi = _rsi(closes)
    macd_values = [
        short - long
        for short, long in zip(_ema(closes, 12), _ema(closes, 26))
    ]
    macd = macd_values[-1]
    macd_signal_value = _ema(macd_values, 9)[-1]

    rsi_score = 1 if rsi < 30 else -1 if rsi > 70 else 0
    if closes[-1] > sma20 > sma50:
        trend_score = 1
    elif closes[-1] < sma20 < sma50:
        trend_score = -1
    else:
        trend_score = 0
    macd_score = 1 if macd > macd_signal_value else -1 if macd < macd_signal_value else 0

    return BinanceTechnicalSnapshot(
        close=closes[-1],
        candle_close_time_ms=candles[-1][0],
        rsi=rsi,
        sma20=sma20,
        sma50=sma50,
        macd=macd,
        macd_signal_value=macd_signal_value,
        rsi_score=rsi_score,
        trend_score=trend_score,
        macd_score=macd_score,
    )


class BinanceTechnicalFeed:
    """Periodically fetches public Binance klines and retains the latest analysis."""

    def __init__(self, config: BotConfig, logger: logging.Logger) -> None:
        self.config = config
        self.logger = logger
        self.latest: BinanceTechnicalSnapshot | None = None

    def _fetch(self) -> BinanceTechnicalSnapshot:
        query = urlencode({
            "symbol": self.config.binance_symbol,
            "interval": self.config.binance_interval,
            "limit": KLINE_LIMIT,
        })
        request = Request(
            f"{BINANCE_KLINES_URL}?{query}",
            headers={"User-Agent": "Kraken-Signal-Bot/1.0"},
        )
        with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            payload: Any = json.load(response)
        return analyze_klines(payload)

    async def run(self) -> None:
        while True:
            try:
                self.latest = await asyncio.to_thread(self._fetch)
                snapshot = self.latest
                self.logger.info(
                    "Binance %s %s completed-candle analysis: close=%.8f, "
                    "RSI(14)=%.2f, SMA(20)=%.8f, SMA(50)=%.8f, "
                    "MACD=%.8f, MACD signal=%.8f, technical score=%+.3f.",
                    self.config.binance_symbol,
                    self.config.binance_interval,
                    snapshot.close,
                    snapshot.rsi,
                    snapshot.sma20,
                    snapshot.sma50,
                    snapshot.macd,
                    snapshot.macd_signal_value,
                    snapshot.score,
                )
            except (OSError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
                self.latest = None
                self.logger.error("Binance technical analysis unavailable; trading will HOLD: %s", exc)
            await asyncio.sleep(self.config.binance_refresh_seconds)
