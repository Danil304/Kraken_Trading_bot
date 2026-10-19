from __future__ import annotations

import configparser
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BotConfig:
    pair: str
    short_ma: int
    long_ma: int
    rsi_period: int
    rsi_overbought: float
    rsi_oversold: float
    momentum_period: int
    initial_balance: float
    position_size_usdt: float
    fee_rate: float
    take_profit_pct: float
    stop_loss_pct: float
    reconnect_seconds: float
    heartbeat_seconds: float
    status_interval_minutes: float
    history_limit: int
    binance_symbol: str
    binance_interval: str
    binance_refresh_seconds: float
    state_file: Path
    log_directory: Path


def load_config(path: Path) -> BotConfig:
    parser = configparser.ConfigParser()
    if not parser.read(path, encoding="utf-8"):
        raise FileNotFoundError(f"Configuration file not found: {path}")

    pair = parser.get("market", "pair").strip().upper().replace("/", "-")
    short_ma = parser.getint("strategy", "short_ma")
    long_ma = parser.getint("strategy", "long_ma")
    rsi_period = parser.getint("strategy", "rsi_period")
    rsi_overbought = parser.getfloat("strategy", "rsi_overbought")
    rsi_oversold = parser.getfloat("strategy", "rsi_oversold")
    momentum_period = parser.getint("strategy", "momentum_period")
    initial_balance = parser.getfloat("simulation", "initial_balance")
    position_size_usdt = parser.getfloat("simulation", "position_size_usdt")
    fee_rate = parser.getfloat("simulation", "fee_rate")
    take_profit_pct = parser.getfloat("simulation", "take_profit_pct")
    stop_loss_pct = parser.getfloat("simulation", "stop_loss_pct")
    reconnect_seconds = parser.getfloat("application", "reconnect_seconds")
    heartbeat_seconds = parser.getfloat("application", "heartbeat_seconds")
    status_interval_minutes = parser.getfloat(
        "application", "status_interval_minutes", fallback=20.0
    )
    history_limit = parser.getint("application", "history_limit")
    binance_symbol = parser.get("binance", "symbol", fallback="BTCUSDT").strip().upper()
    binance_interval = parser.get("binance", "interval", fallback="1h").strip()
    binance_refresh_seconds = parser.getfloat("binance", "refresh_seconds", fallback=300.0)

    if pair.count("-") != 1 or not all(pair.split("-")):
        raise ValueError("market.pair must use BASE-QUOTE format, for example BTC-USDT")
    if short_ma < 1 or long_ma <= short_ma:
        raise ValueError("long_ma must be greater than short_ma, and both must be positive")
    if min(rsi_period, momentum_period, history_limit) < 1:
        raise ValueError("Indicator periods and history_limit must be positive")
    if not 0 < rsi_oversold < rsi_overbought < 100:
        raise ValueError("RSI thresholds must satisfy 0 < oversold < overbought < 100")
    if initial_balance <= 0 or position_size_usdt <= 0:
        raise ValueError("Initial balance and simulated position size must be positive")
    if position_size_usdt * (1 + fee_rate) > initial_balance:
        raise ValueError("position_size_usdt plus entry fee cannot exceed initial_balance")
    if not 0 <= fee_rate < 1:
        raise ValueError("fee_rate must be in the range [0, 1)")
    if take_profit_pct <= 0:
        raise ValueError("take_profit_pct must be positive")
    if not 2 <= stop_loss_pct <= 4:
        raise ValueError("stop_loss_pct must be between 2 and 4")
    if reconnect_seconds <= 0 or not 0 < heartbeat_seconds < 10:
        raise ValueError("Reconnect must be positive and heartbeat_seconds must be below 10")
    if status_interval_minutes <= 0:
        raise ValueError("status_interval_minutes must be positive")
    if not binance_symbol.isalnum():
        raise ValueError("binance.symbol must contain only letters and digits")
    if binance_symbol != pair.replace("-", ""):
        raise ValueError("binance.symbol must match market.pair with the separator removed")
    if binance_interval not in {
        "1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h",
        "8h", "12h", "1d", "3d", "1w", "1M",
    }:
        raise ValueError("binance.interval is not a supported Binance kline interval")
    if binance_refresh_seconds <= 0:
        raise ValueError("binance.refresh_seconds must be positive")

    root = path.resolve().parent
    state_file = root / parser.get("application", "state_file")
    log_directory = root / parser.get("application", "log_directory")
    return BotConfig(
        pair=pair,
        short_ma=short_ma,
        long_ma=long_ma,
        rsi_period=rsi_period,
        rsi_overbought=rsi_overbought,
        rsi_oversold=rsi_oversold,
        momentum_period=momentum_period,
        initial_balance=initial_balance,
        position_size_usdt=position_size_usdt,
        fee_rate=fee_rate,
        take_profit_pct=take_profit_pct,
        stop_loss_pct=stop_loss_pct,
        reconnect_seconds=reconnect_seconds,
        heartbeat_seconds=heartbeat_seconds,
        status_interval_minutes=status_interval_minutes,
        history_limit=history_limit,
        binance_symbol=binance_symbol,
        binance_interval=binance_interval,
        binance_refresh_seconds=binance_refresh_seconds,
        state_file=state_file,
        log_directory=log_directory,
    )
