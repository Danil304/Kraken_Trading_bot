from __future__ import annotations

import argparse
import asyncio
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from account import CEXIOAccountClient
from cexio_feed import CEXIODataFeed
from binance_technicals import BinanceTechnicalFeed
from config import BotConfig, load_config
from indicators import Indicators
from price_history import PriceHistory
from simulation import Simulation
from state import StateStore
from statistics import Statistics
from strategy import Strategy
from telemetry import SignalLogger


BANNER = """
========================================================
        CEX.IO BTC/USDT SIGNAL BOT - V1
        SIMULATION MODE - NO REAL TRADING
========================================================
"""


def required_indicator_samples(config: BotConfig) -> int:
    return max(
        config.long_ma + 1,
        config.rsi_period + 1,
        config.momentum_period + 1,
    )


def log_account_balances(
    signal_logger: SignalLogger, balances: dict[str, object], label: str
) -> None:
    signal_logger.info("%s", label)
    if not balances:
        signal_logger.info("No Spot Trading account balances were returned.")
        return
    for account_id, assets in sorted(balances.items()):
        account_name = account_id or "main"
        if not isinstance(assets, dict):
            raise RuntimeError(f"CEX.IO returned invalid balance data for account {account_name}.")
        for asset, amounts in sorted(assets.items()):
            if not isinstance(amounts, dict):
                raise RuntimeError(f"CEX.IO returned invalid {asset} balance data.")
            signal_logger.info(
                "CEX.IO account balance | %s | %s: %s (on hold: %s)",
                account_name,
                asset,
                amounts.get("balance", "unknown"),
                amounts.get("balanceOnHold", "unknown"),
            )


def log_simulated_wallet(
    signal_logger: SignalLogger,
    stats: Statistics,
    simulation: Simulation,
    current_price: float | None,
    label: str = "SIMULATED wallet",
) -> None:
    summary = stats.summarize(simulation.state, current_price)
    signal_logger.info(
        "%s | cash %.2f USDT | equity %.2f USDT (last-price mark) | "
        "total P/L %+.2f USDT (%+.2f%%) | "
        "closed trades %d (%d wins, %d losses; win rate %.1f%%) | best/worst %+.2f/%+.2f USDT.",
        label,
        summary["cash_balance"],
        summary["current_balance"],
        summary["total_pnl"],
        summary["total_pnl"] / summary["starting_balance"] * 100,
        summary["trades"],
        summary["winning_trades"],
        summary["losing_trades"],
        summary["win_rate"],
        summary["best_trade"],
        summary["worst_trade"],
    )
    position = simulation.state.get("position")
    if position and current_price is not None:
        amount = float(position["amount"])
        entry_price = float(position["entry_price"])
        unrealized_pnl = (
            amount * current_price * (1 - simulation.config.fee_rate)
            - float(position["entry_cost"])
        )
        signal_logger.info(
            "Open simulated position: %.8f BTC from %.8f USDT; "
            "estimated net unrealized P/L %+.2f USDT (%+.3f%%).",
            amount,
            entry_price,
            unrealized_pnl,
            simulation.net_return_pct(current_price),
        )
    elif position:
        signal_logger.info(
            "Open simulated position: %.8f BTC from %.8f USDT; current P/L unavailable without a market price.",
            float(position["amount"]),
            float(position["entry_price"]),
        )
    else:
        signal_logger.info("Open simulated position: none.")


def print_statistics(stats: Statistics, simulation: Simulation, price: float | None) -> None:
    result = stats.summarize(simulation.state, price)
    position = simulation.state.get("position")
    position_text = f"LONG {float(position['amount']):.8f} BTC @ {float(position['entry_price']):,.2f}" if position else "NONE"
    print("\n========================================================")
    print("                 SIMULATION RESULTS")
    print("========================================================")
    print(f"Starting balance:     {result['starting_balance']:,.2f} USDT")
    print(f"Current balance:      {result['current_balance']:,.2f} USDT (mark-to-market)")
    print(f"Available balance:    {result['cash_balance']:,.2f} USDT")
    print(f"Trades:               {result['trades']}")
    print(f"Winning trades:       {result['winning_trades']}")
    print(f"Losing trades:        {result['losing_trades']}")
    print(f"Win rate:             {result['win_rate']:.1f}%")
    print(f"Total P/L:            {result['total_pnl']:+,.2f} USDT")
    print(f"Best trade:           {result['best_trade']:+,.2f} USDT")
    print(f"Worst trade:          {result['worst_trade']:+,.2f} USDT")
    print(f"Current position:     {position_text}")
    print("========================================================\n")


def checkpoint(store: StateStore, history: PriceHistory, simulation: Simulation) -> None:
    store.data.update({
        "balance": float(simulation.state["balance"]),
        "position": simulation.state.get("position"),
        "closed_trades": simulation.state["closed_trades"],
        "samples": history.export_samples(),
        "trade_ids": history.export_trade_ids(),
    })
    store.save()


async def run(config: BotConfig) -> None:
    print(BANNER)
    signal_logger = SignalLogger(config.log_directory)
    api_key = os.environ.get("CEX_API_KEY", "").strip()
    api_secret = os.environ.get("CEX_API_SECRET", "").strip()
    account_client: CEXIOAccountClient | None = None
    if bool(api_key) != bool(api_secret):
        raise ValueError("Set both CEX_API_KEY and CEX_API_SECRET, or leave both unset.")
    if api_key:
        signal_logger.info("Verifying CEX.IO account access and retrieving read-only balances...")
        account_client = CEXIOAccountClient(api_key, api_secret)
        balances = await asyncio.to_thread(account_client.get_balances)
        log_account_balances(
            signal_logger, balances, "CEX.IO account verification succeeded. Spot balances:"
        )
    else:
        signal_logger.warning(
            "CEX_API_KEY and CEX_API_SECRET are not set; skipping account verification and running public-data-only simulation."
        )

    store = StateStore(config.state_file, config.initial_balance)
    history = PriceHistory(config.history_limit, store.data.get("samples", []), store.data.get("trade_ids", []))
    store.data.setdefault("initial_balance", config.initial_balance)
    simulation = Simulation(config, store.data)
    indicator_engine = Indicators(config)
    strategy = Strategy(config)
    stats = Statistics()
    feed = CEXIODataFeed(config, signal_logger.logger)
    binance_feed = BinanceTechnicalFeed(config, signal_logger.logger)
    binance_task = asyncio.create_task(binance_feed.run())
    session_started = time.monotonic()
    report_state: dict[str, object] = {
        "latest_price": history.prices[-1] if history.samples else None,
        "latest_trade_time": history.last_timestamp_ms,
        "live_trade_count": 0,
    }

    async def periodic_status_report() -> None:
        while True:
            await asyncio.sleep(config.status_interval_minutes * 60)
            elapsed_minutes = (time.monotonic() - session_started) / 60
            current_price = report_state["latest_price"]
            if not isinstance(current_price, (int, float)):
                current_price = None
            sample_count = len(history.samples)
            required_samples = required_indicator_samples(config)
            missing_samples = max(0, required_samples - sample_count)
            indicator_values = indicator_engine.calculate(history.prices)
            indicators_ready = indicator_values.ready
            report_time = datetime.now().astimezone().isoformat(timespec="seconds")

            signal_logger.info(
                "================ %.0f-MINUTE STATUS (%s) ================",
                config.status_interval_minutes,
                report_time,
            )
            signal_logger.info(
                "Runtime %.1f min | accepted live trades %d | CEX.IO price samples %d/%d.",
                elapsed_minutes,
                report_state["live_trade_count"],
                sample_count,
                required_samples,
            )
            if not indicators_ready and missing_samples:
                signal_logger.info(
                    "Local indicators not ready: need %d more unique price samples.",
                    missing_samples,
                )
            elif indicators_ready:
                signal_logger.info(
                    "Local indicators READY: SMA(%d)=%.8f, RSI(%d)=%.2f, momentum(%d)=%+.4f%%.",
                    config.short_ma,
                    indicator_values.short_ma,
                    config.rsi_period,
                    indicator_values.rsi,
                    config.momentum_period,
                    indicator_values.momentum_pct,
                )
            else:
                signal_logger.error(
                    "Local indicators are not ready despite %d/%d samples; inspect the price history.",
                    sample_count,
                    required_samples,
                )

            last_trade_ms = report_state["latest_trade_time"]
            if isinstance(last_trade_ms, int):
                last_trade_time = datetime.fromtimestamp(
                    last_trade_ms / 1000, tz=timezone.utc
                ).astimezone().isoformat(timespec="seconds")
                signal_logger.info(
                    "Latest CEX.IO trade: %s at %s (%.0f seconds ago).",
                    f"{current_price:,.8f}" if current_price is not None else "unavailable",
                    last_trade_time,
                    max(0.0, time.time() - last_trade_ms / 1000),
                )
            else:
                signal_logger.info("No accepted CEX.IO trade observed yet.")

            if binance_feed.latest is None:
                signal_logger.warning("Latest Binance technical analysis is unavailable.")
            else:
                signal_logger.info(
                    "Latest Binance completed-candle analysis: score %+.3f, close %.8f, candle closed %s.",
                    binance_feed.latest.score,
                    binance_feed.latest.close,
                    datetime.fromtimestamp(
                        binance_feed.latest.candle_close_time_ms / 1000,
                        tz=timezone.utc,
                    ).astimezone().isoformat(timespec="seconds"),
                )

            log_simulated_wallet(signal_logger, stats, simulation, current_price)

            if account_client is not None:
                try:
                    balances = await asyncio.to_thread(account_client.get_balances)
                    log_account_balances(
                        signal_logger,
                        balances,
                        "Latest read-only CEX.IO account balances (also recorded in session log):",
                    )
                except (OSError, RuntimeError, ValueError) as exc:
                    signal_logger.error(
                        "Could not refresh CEX.IO account balances for status report: %s",
                        exc,
                    )
            else:
                signal_logger.info(
                    "Real CEX.IO balances not available; account credentials are not configured."
                )
            signal_logger.info("========================================================")

    status_task = asyncio.create_task(periodic_status_report())

    signal_logger.info("Starting application in SIMULATION MODE; signals affect only the local virtual portfolio.")
    signal_logger.info("This run's complete log is being written to %s.", signal_logger.session_log_path)
    signal_logger.info(
        "Virtual settings: starting balance %.2f USDT, position size %.2f USDT, "
        "take-profit target +%.2f%% and stop-loss -%.2f%% net after estimated fees.",
        config.initial_balance,
        config.position_size_usdt,
        config.take_profit_pct,
        config.stop_loss_pct,
    )
    signal_logger.info("Configuration loaded: market=%s, SMA=%d/%d, RSI=%d, momentum=%d samples.",
                        config.pair, config.short_ma, config.long_ma, config.rsi_period, config.momentum_period)
    signal_logger.info(
        "Combined decision weights: local strategy=%.2f, Binance technicals=%.2f, threshold=%.2f.",
        strategy.LOCAL_WEIGHT, strategy.BINANCE_WEIGHT, strategy.TRADE_THRESHOLD,
    )
    signal_logger.info("Connecting to the CEX.IO public market-data WebSocket...")
    signal_logger.info("Restored %d local price samples, %d closed simulated trades; virtual cash %.2f USDT.",
                        len(history.samples), len(simulation.state["closed_trades"]), simulation.state["balance"])
    if simulation.has_position:
        signal_logger.info("Restored simulated position: %s BTC at %.8f USDT.",
                            simulation.state["position"]["amount"], simulation.state["position"]["entry_price"])

    last_checkpoint = time.monotonic()
    last_price: float | None = history.prices[-1] if history.samples else None
    try:
        async for trade in feed.stream():
            if not history.add(trade):
                continue
            last_price = trade.price
            report_state["latest_price"] = trade.price
            report_state["latest_trade_time"] = trade.timestamp_ms

            if trade.is_snapshot:
                if len(history.samples) == 1 or len(history.samples) % 50 == 0:
                    signal_logger.info("Loaded public trade-history sample; local price samples: %d.", len(history.samples))
                continue

            report_state["live_trade_count"] = int(report_state["live_trade_count"]) + 1
            timestamp = datetime.fromtimestamp(trade.timestamp_ms / 1000, tz=timezone.utc)
            signal_logger.info(
                "%s = %s USDT",
                config.pair.replace("-", "/"),
                f"{trade.price:,.8f}",
            )
            signal_logger.info("Updating price history... Price samples: %d", len(history.samples))
            values = indicator_engine.calculate(history.prices)
            if values.ready:
                signal_logger.info("SMA(%d) = %.8f USDT | SMA(%d) = %.8f USDT",
                                   config.short_ma, values.short_ma, config.long_ma, values.long_ma)
                signal_logger.info("RSI(%d) = %.2f | Momentum(%d) = %+.4f%%",
                                   config.rsi_period, values.rsi, config.momentum_period, values.momentum_pct)
            else:
                signal_logger.info(
                    "Not enough CEX.IO trade samples for local indicators (%d samples); local strategy score is neutral.",
                    len(history.samples),
                )

            signal_logger.info("Evaluating combined CEX.IO and Binance strategy score...")
            decision = strategy.evaluate(values, simulation.has_position, binance_feed.latest)
            decision = simulation.apply_exit_policy(decision, trade.price)
            signal_logger.info("Combined decision: %s", decision.signal)
            for reason in decision.reasons:
                signal_logger.info("Reason: %s", reason)

            pnl: float | None = None
            if decision.signal in ("BUY", "SELL"):
                signal_logger.info("--------------------------------------------------------")
                signal_logger.info("*** SIMULATED %s SIGNAL ***", decision.signal)
                signal_logger.info(
                    "CEX.IO execution reference price: %s USDT",
                    f"{trade.price:,.8f}",
                )
                for reason in decision.reasons:
                    signal_logger.info("- %s", reason)
                signal_logger.info("--------------------------------------------------------")
                result = simulation.execute(decision.signal, trade.price, timestamp)
                if result and not result["ok"]:
                    signal_logger.error("Simulation could not apply %s signal: %s", decision.signal, result["message"])
                elif result and result["side"] == "BUY":
                    signal_logger.info("SIMULATION: BUY (local virtual portfolio only).")
                    signal_logger.info("Virtual position opened: %.8f BTC at %.8f USDT; estimated fee %.8f USDT.",
                                       result["amount"], result["price"], result["fee"])
                elif result and result["side"] == "SELL":
                    pnl = result["pnl"]
                    signal_logger.info("SIMULATION: SELL (local virtual portfolio only).")
                    signal_logger.info("Entry: %.8f | Exit: %.8f | Amount: %.8f BTC",
                                       result["trade"]["entry_price"], result["price"], result["amount"])
                    signal_logger.info("Simulated net P/L after configured fees: %+.8f USDT", pnl)
                    print_statistics(stats, simulation, trade.price)
                checkpoint(store, history, simulation)
            signal_logger.signal(timestamp, trade.price, decision.signal,
                                 " ".join(decision.reasons), "LONG" if simulation.has_position else "NONE", pnl)

            if time.monotonic() - last_checkpoint >= 30:
                checkpoint(store, history, simulation)
                last_checkpoint = time.monotonic()
    finally:
        status_task.cancel()
        try:
            await status_task
        except asyncio.CancelledError:
            pass
        binance_task.cancel()
        try:
            await binance_task
        except asyncio.CancelledError:
            pass
        finally:
            checkpoint(store, history, simulation)
            print_statistics(stats, simulation, last_price)
            log_simulated_wallet(
                signal_logger, stats, simulation, last_price, "FINAL SIMULATED wallet"
            )
            for handler in list(signal_logger.logger.handlers):
                handler.close()
                signal_logger.logger.removeHandler(handler)


def main() -> None:
    parser = argparse.ArgumentParser(description="CEX.IO read-only market signal bot with local trade simulation")
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("config.ini"),
                        help="Path to INI configuration (defaults to this folder's config.ini)")
    args = parser.parse_args()
    try:
        config = load_config(args.config)
        asyncio.run(run(config))
    except KeyboardInterrupt:
        print("\nShutdown requested; local simulation state has been saved.")
    except Exception as exc:
        logging.getLogger("cex_signal_bot").exception("Fatal startup/runtime error: %s", exc)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
