from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator

from kraken_account import KrakenAccountClient
from kraken_feed import KrakenDataFeed
from binance_technicals import BinanceTechnicalFeed
from config import BotConfig, load_config
from indicators import Indicators
from live_trading import LiveTrading
from models import MarketTrade, StrategyDecision
from price_history import PriceHistory
from position_dashboard import PositionDashboard, build_dashboard_snapshot
from simulation import Simulation
from state import StateStore
from statistics import Statistics
from strategy import Strategy
from telemetry import SignalLogger


BANNER = """
========================================================
        KRAKEN BTC/USDT SIGNAL BOT - V1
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
        if isinstance(assets, dict):
            if all(isinstance(value, str) for value in assets.values()):
                balance = assets.get("balance", "unknown")
                available = (
                    float(assets.get("balance", "0"))
                    + float(assets.get("credit", "0"))
                    - float(assets.get("credit_used", "0"))
                    - float(assets.get("hold_trade", "0"))
                )
                signal_logger.info(
                    "Kraken account balance | main | %s: %s (available: %.8f)",
                    account_name,
                    balance,
                    available,
                )
                continue
            for asset, amounts in sorted(assets.items()):
                if not isinstance(amounts, dict):
                    raise RuntimeError(f"Kraken returned invalid {asset} balance data.")
                signal_logger.info(
                    "Kraken account balance | %s | %s: %s (on hold: %s)",
                    account_name,
                    asset,
                    amounts.get("balance", "unknown"),
                    amounts.get("balanceOnHold", "unknown"),
                )
        elif isinstance(assets, str):
            signal_logger.info("Kraken account balance | %s | %s: %s", account_name, account_id, assets)
        else:
            raise RuntimeError(f"Kraken returned invalid balance data for {account_name}.")


def confirm_live_trading() -> None:
    if not sys.stdin.isatty():
        raise RuntimeError("Real trading requires an interactive terminal for live confirmation.")
    print(
        "\nREAL TRADING SELECTED: market orders can spend or sell real Kraken funds.\n"
        "Only use API keys with Query Funds, Query Open/Closed Orders, and Create/Modify Orders;\n"
        "do not enable withdrawal permissions. Type REAL to continue."
    )
    try:
        confirmation = input("Type REAL to enable real orders: ").strip()
    except EOFError as exc:
        raise RuntimeError("Live trading was not confirmed; no orders were submitted.") from exc
    if confirmation != "REAL":
        raise RuntimeError("Live trading was not confirmed; no orders were submitted.")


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
    if simulation.positions and current_price is not None:
        signal_logger.info(
            "Open simulated positions: %d/%d.",
            simulation.position_count,
            simulation.config.max_open_positions,
        )
        for position in simulation.positions:
            amount = float(position["amount"])
            entry_price = float(position["entry_price"])
            unrealized_pnl = (
                amount * current_price * (1 - simulation.config.fee_rate)
                - float(position["entry_cost"])
            )
            signal_logger.info(
                "Position %d: %.8f BTC from %.8f USDT; estimated net unrealized "
                "P/L %+.2f USDT (%+.3f%%).",
                int(position["position_id"]),
                amount,
                entry_price,
                unrealized_pnl,
                simulation.net_return_pct(current_price, position),
            )
    elif simulation.positions:
        signal_logger.info(
            "%d/%d simulated positions are open; current P/L unavailable without a market price.",
            simulation.position_count,
            simulation.config.max_open_positions,
        )
    else:
        signal_logger.info("Open simulated position: none.")


def print_statistics(stats: Statistics, simulation: Simulation, price: float | None) -> None:
    result = stats.summarize(simulation.state, price)
    position_text = (
        ", ".join(
            f"#{int(position['position_id'])} {float(position['amount']):.8f} BTC "
            f"@ {float(position['entry_price']):,.2f}"
            for position in simulation.positions
        )
        if simulation.positions else "NONE"
    )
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
    print(
        f"Open positions:       {simulation.position_count}/"
        f"{simulation.config.max_open_positions} ({position_text})"
    )
    print("========================================================\n")


def checkpoint(
    store: StateStore | None,
    history: PriceHistory,
    simulation: Simulation,
    live_trading: LiveTrading | None = None,
) -> None:
    if live_trading is not None:
        live_trading.state["samples"] = history.export_samples()
        live_trading.state["trade_ids"] = history.export_trade_ids()
        live_trading.save()
        return
    if store is None:
        raise RuntimeError("Simulation state store is unavailable.")
    store.data.update({
        "balance": float(simulation.state["balance"]),
        "positions": simulation.positions,
        "next_position_id": simulation.state["next_position_id"],
        "last_entry_candle_time_ms": simulation.state["last_entry_candle_time_ms"],
        "closed_trades": simulation.state["closed_trades"],
        "samples": history.export_samples(),
        "trade_ids": history.export_trade_ids(),
    })
    store.save()


async def stream_until_dashboard_closes(
    feed: KrakenDataFeed, stop_event: asyncio.Event
) -> AsyncIterator[MarketTrade]:
    stream = feed.stream()
    iterator = stream.__aiter__()
    next_trade: asyncio.Task[MarketTrade] | None = None
    try:
        while not stop_event.is_set():
            next_trade = asyncio.create_task(iterator.__anext__())
            stopped = asyncio.create_task(stop_event.wait())
            done, _ = await asyncio.wait(
                (next_trade, stopped), return_when=asyncio.FIRST_COMPLETED
            )
            if stopped in done:
                next_trade.cancel()
                await asyncio.gather(next_trade, return_exceptions=True)
                next_trade = None
                return
            stopped.cancel()
            await asyncio.gather(stopped, return_exceptions=True)
            try:
                yield next_trade.result()
            except StopAsyncIteration:
                return
            next_trade = None
    finally:
        if next_trade is not None and not next_trade.done():
            next_trade.cancel()
            await asyncio.gather(next_trade, return_exceptions=True)
        await stream.aclose()


async def run(config: BotConfig, mode: str = "simulation") -> None:
    if mode not in {"simulation", "real"}:
        raise ValueError(f"Unsupported run mode: {mode}")
    if mode == "real":
        confirm_live_trading()
    print(
        BANNER.replace(
            "SIMULATION MODE - NO REAL TRADING",
            "REAL TRADING - LIVE ORDERS" if mode == "real" else "SIMULATION MODE - NO REAL TRADING",
        )
    )
    signal_logger = SignalLogger(config.log_directory)
    api_key = os.environ.get("KRAKEN_API_KEY", "").strip()
    api_secret = os.environ.get("KRAKEN_API_SECRET", "").strip()
    account_client: KrakenAccountClient | None = None
    live_trading: LiveTrading | None = None
    if mode == "real":
        if not api_key or not api_secret:
            raise ValueError(
                "Real trading requires both KRAKEN_API_KEY and KRAKEN_API_SECRET."
            )
        account_client = KrakenAccountClient(api_key, api_secret)
        balances = await asyncio.to_thread(account_client.get_extended_balances)
        live_trading = LiveTrading(config, account_client, config.live_state_file)
        live_trading.balances = balances
        log_account_balances(
            signal_logger,
            balances,
            "Read-only Kraken balances verified before enabling live orders:",
        )
    elif bool(api_key) != bool(api_secret):
        raise ValueError("Set both KRAKEN_API_KEY and KRAKEN_API_SECRET, or leave both unset.")
    elif api_key:
        signal_logger.info("Verifying Kraken account access and retrieving read-only balances...")
        account_client = KrakenAccountClient(api_key, api_secret)
        balances = await asyncio.to_thread(account_client.get_balances)
        log_account_balances(
            signal_logger, balances, "Kraken account verification succeeded. Spot balances:"
        )
    else:
        signal_logger.warning(
            "KRAKEN_API_KEY and KRAKEN_API_SECRET are not set; skipping account verification and running public-data-only market data."
        )

    if live_trading is None:
        store: StateStore | None = StateStore(config.state_file, config.initial_balance)
        store.data.setdefault("initial_balance", config.initial_balance)
        simulation_state = store.data
        history_data = store.data
    else:
        store = None
        simulation_state = {
            "initial_balance": config.initial_balance,
            "balance": config.initial_balance,
            "positions": [],
            "closed_trades": [],
        }
        history_data = live_trading.state
    history = PriceHistory(
        config.history_limit,
        history_data.get("samples", []),
        history_data.get("trade_ids", []),
    )
    simulation = Simulation(config, simulation_state)
    indicator_engine = Indicators(config)
    strategy = Strategy(config)
    stats = Statistics()
    feed = KrakenDataFeed(config, signal_logger.logger)
    binance_feed = BinanceTechnicalFeed(config, signal_logger.logger)
    session_started = time.monotonic()
    report_state: dict[str, object] = {
        "latest_price": history.prices[-1] if history.samples else None,
        "latest_trade_time": history.last_timestamp_ms,
        "live_trade_count": 0,
        "last_signal": "HOLD",
    }
    stop_event = asyncio.Event()
    dashboard: PositionDashboard | None = None

    def publish_dashboard() -> None:
        if dashboard is None:
            return
        current_price = report_state["latest_price"]
        if not isinstance(current_price, (int, float)):
            current_price = None
        trade_time = report_state["latest_trade_time"]
        dashboard_state = (
            live_trading.state if live_trading is not None else simulation.state
        )
        dashboard.publish(
            build_dashboard_snapshot(
                config=config,
                mode=mode,
                state=dashboard_state,
                current_price=current_price,
                price_timestamp_ms=trade_time if isinstance(trade_time, int) else None,
                connection=feed.connection_state,
                balances=live_trading.balances if live_trading is not None else None,
                last_signal=str(report_state["last_signal"]),
                pending_order=(
                    live_trading.has_pending_order
                    if live_trading is not None else False
                ),
            )
        )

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
                "Runtime %.1f min | accepted live trades %d | Kraken price samples %d/%d.",
                elapsed_minutes,
                report_state["live_trade_count"],
                sample_count,
                required_samples,
            )
            feed_diagnostics = feed.diagnostics()
            last_frame_age = feed_diagnostics["last_ws_age_seconds"]
            if last_frame_age is None:
                frame_activity = "no WebSocket frames received"
            else:
                frame_activity = (
                    f"last frame {last_frame_age:.0f}s ago "
                    f"(event={feed_diagnostics['last_ws_event']})"
                )
            event_summary = ", ".join(
                f"{event}={count}"
                for event, count in sorted(
                    feed_diagnostics["event_counts"].items(),
                    key=lambda item: (-item[1], item[0]),
                )[:10]
            ) or "none"
            remaining_events = max(0, len(feed_diagnostics["event_counts"]) - 10)
            if remaining_events:
                event_summary += f", plus {remaining_events} other event types"
            message_counts = feed_diagnostics["message_counts"]
            ticker_price = feed_diagnostics["latest_ticker_price"]
            ticker_age = feed_diagnostics["ticker_age_seconds"]
            ticker_status = (
                "unavailable"
                if ticker_price is None
                else f"{ticker_price:.8f} ({ticker_age:.0f}s ago)"
            )
            signal_logger.info(
                "Kraken feed diagnostics | socket=%s, connection attempts=%d, %s; "
                "frames=%d; events=[%s].",
                feed_diagnostics["connection_state"],
                feed_diagnostics["connection_attempts"],
                frame_activity,
                feed_diagnostics["websocket_frames"],
                event_summary,
            )
            last_update_age = feed_diagnostics["last_trade_update_age_seconds"]
            signal_logger.info(
                "Kraken trade diagnostics | live updates received=%d (last %s), "
                "parsed=%d, invalid=%d, other-pair=%d, ignored messages=%d, "
                "malformed frames=%d; history rows parsed=%d (invalid=%d); "
                "local duplicates rejected=%d, out-of-order live trades rejected=%d; "
                "last fetched ticker=%s.",
                message_counts.get("trade_updates_received", 0),
                "never" if last_update_age is None else f"{last_update_age:.0f}s ago",
                message_counts.get("trade_updates_parsed", 0),
                message_counts.get("invalid_trade_updates", 0),
                message_counts.get("other_pair_trade_messages", 0),
                message_counts.get("ignored_messages", 0),
                message_counts.get("malformed_frames", 0),
                message_counts.get("history_rows_parsed", 0),
                message_counts.get("invalid_history_rows", 0),
                history.rejected_duplicates,
                history.rejected_out_of_order,
                ticker_status,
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
                    "Latest Kraken trade: %s at %s (%.0f seconds ago).",
                    f"{current_price:,.8f}" if current_price is not None else "unavailable",
                    last_trade_time,
                    max(0.0, time.time() - last_trade_ms / 1000),
                )
            else:
                signal_logger.info("No accepted Kraken trade observed yet.")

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

            if live_trading is not None:
                try:
                    live_trading.refresh_balances()
                    signal_logger.info("%s", live_trading.summary(current_price))
                except (OSError, RuntimeError, ValueError) as exc:
                    signal_logger.error("Could not refresh real wallet status: %s", exc)
            else:
                log_simulated_wallet(signal_logger, stats, simulation, current_price)

            if account_client is not None and live_trading is None:
                try:
                    balances = await asyncio.to_thread(account_client.get_balances)
                    log_account_balances(
                        signal_logger,
                        balances,
                        "Latest read-only Kraken account balances (also recorded in session log):",
                    )
                except (OSError, RuntimeError, ValueError) as exc:
                    signal_logger.error(
                        "Could not refresh Kraken account balances for status report: %s",
                        exc,
                    )
            elif live_trading is None:
                signal_logger.info(
                    "Real Kraken balances not available; account credentials are not configured."
                )
            signal_logger.info("========================================================")
            publish_dashboard()

    async def refresh_dashboard_status() -> None:
        while not stop_event.is_set():
            publish_dashboard()
            await asyncio.sleep(1)

    dashboard = PositionDashboard(on_close=stop_event.set)
    dashboard.start()
    publish_dashboard()
    dashboard_task = asyncio.create_task(dashboard.run(stop_event))
    dashboard_status_task = asyncio.create_task(refresh_dashboard_status())
    binance_task = asyncio.create_task(binance_feed.run())
    status_task = asyncio.create_task(periodic_status_report())

    signal_logger.info(
        "Starting application in %s MODE.",
        "REAL TRADING" if live_trading is not None else "SIMULATION",
    )
    signal_logger.info("This run's complete log is being written to %s.", signal_logger.session_log_path)
    if live_trading is None:
        signal_logger.info(
            "Virtual settings: starting balance %.2f USDT, allocation %.0f%% of current "
            "wallet equity per position (including estimated entry fee), up to %d "
            "independent positions, estimated fee %.2f%% per side, take-profit target "
            "+%.2f%% and stop-loss -%.2f%% net after estimated fees.",
            config.initial_balance,
            config.position_fraction * 100,
            config.max_open_positions,
            config.fee_rate * 100,
            config.take_profit_pct,
            config.stop_loss_pct,
        )
    else:
        signal_logger.info(
            "Real order limits: %.2f-%.2f USDT per position, up to %d tracked positions; "
            "target sizing uses %.0f%% of available quote balance (estimated fee %.2f%%).",
            config.min_position_usdt,
            config.max_position_usdt,
            config.max_open_positions,
            config.position_fraction * 100,
            config.fee_rate * 100,
        )
    signal_logger.info("Configuration loaded: market=%s, SMA=%d/%d, RSI=%d, momentum=%d samples.",
                        config.pair, config.short_ma, config.long_ma, config.rsi_period, config.momentum_period)
    signal_logger.info(
        "Combined decision weights: local strategy=%.2f, Binance technicals=%.2f, "
        "BUY threshold=+%.2f, SELL threshold=-%.2f.",
        strategy.LOCAL_WEIGHT,
        strategy.BINANCE_WEIGHT,
        config.buy_score_threshold,
        config.sell_score_threshold,
    )
    signal_logger.info("Connecting to the Kraken public market-data WebSocket...")
    if live_trading is None:
        signal_logger.info("Restored %d local price samples, %d closed simulated trades; virtual cash %.2f USDT.",
                           len(history.samples), len(simulation.state["closed_trades"]), simulation.state["balance"])
    else:
        signal_logger.info(
            "Restored %d local price samples and %d tracked real positions; %s.",
            len(history.samples),
            live_trading.position_count,
            live_trading.summary(last_price),
        )
        if live_trading.has_pending_order:
            signal_logger.warning(
                "A prior Kraken order is still pending; the bot will reconcile it before submitting another."
            )
    if simulation.migrated_initial_balance_delta and live_trading is None:
        signal_logger.info(
            "Migrated saved virtual starting balance by +%.2f USDT; the same amount "
            "was added to virtual cash, preserving prior profit/loss.",
            simulation.migrated_initial_balance_delta,
        )
    if simulation.has_position and live_trading is None:
        signal_logger.info(
            "Restored %d independent simulated positions: %s.",
            simulation.position_count,
            ", ".join(
                "#%d %.8f BTC at %.8f USDT"
                % (
                    int(position["position_id"]),
                    float(position["amount"]),
                    float(position["entry_price"]),
                )
                for position in simulation.positions
            ),
        )

    last_checkpoint = time.monotonic()
    last_price: float | None = history.prices[-1] if history.samples else None
    try:
        async for trade in stream_until_dashboard_closes(feed, stop_event):
            if not history.add(trade):
                continue
            last_price = trade.price
            report_state["latest_price"] = trade.price
            report_state["latest_trade_time"] = trade.timestamp_ms

            if trade.is_snapshot:
                publish_dashboard()
                if len(history.samples) == 1 or len(history.samples) % 50 == 0:
                    signal_logger.info("Loaded public trade-history sample; local price samples: %d.", len(history.samples))
                continue

            if live_trading is not None and live_trading.has_pending_order:
                try:
                    reconciliation = await asyncio.to_thread(
                        live_trading.poll_pending_order
                    )
                    if reconciliation:
                        signal_logger.info("%s", reconciliation)
                except (OSError, RuntimeError, ValueError) as exc:
                    signal_logger.error(
                        "Could not reconcile the pending Kraken order; no new live order will be submitted: %s",
                        exc,
                    )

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
                    "Not enough Kraken trade samples for local indicators (%d samples); local strategy score is neutral.",
                    len(history.samples),
                )

            signal_logger.info("Evaluating combined Kraken and Binance strategy score...")
            binance_snapshot = binance_feed.latest
            decision = strategy.evaluate(
                values,
                live_trading.has_position if live_trading is not None else simulation.has_position,
                binance_snapshot,
                live_trading.can_open_position_at(trade.price)
                if live_trading is not None
                else simulation.can_open_position_at(trade.price),
            )
            if decision.signal == "BUY":
                if binance_snapshot is None:
                    decision = StrategyDecision(
                        "HOLD",
                        (*decision.reasons, "BUY skipped: no completed Binance candle is available."),
                    )
                elif not (
                    live_trading.entry_allowed_on_candle(
                        binance_snapshot.candle_close_time_ms
                    )
                    if live_trading is not None
                    else simulation.entry_allowed_on_candle(
                    binance_snapshot.candle_close_time_ms
                    )
                ):
                    decision = StrategyDecision(
                        "HOLD",
                        (
                            *decision.reasons,
                            "BUY skipped: a position was already opened from this completed "
                            f"Binance candle ({binance_snapshot.candle_close_time_ms}).",
                        ),
                    )
            decision = (
                live_trading.apply_exit_policy(decision, trade.price)
                if live_trading is not None
                else simulation.apply_exit_policy(decision, trade.price)
            )
            signal_logger.info("Combined decision: %s", decision.signal)
            report_state["last_signal"] = decision.signal
            for reason in decision.reasons:
                signal_logger.info("Reason: %s", reason)

            pnl: float | None = None
            if decision.signal in ("BUY", "SELL"):
                signal_logger.info("--------------------------------------------------------")
                signal_logger.info(
                    "*** %s %s SIGNAL ***",
                    "REAL" if live_trading is not None else "SIMULATED",
                    decision.signal,
                )
                signal_logger.info(
                    "Kraken execution reference price: %s USDT",
                    f"{trade.price:,.8f}",
                )
                for reason in decision.reasons:
                    signal_logger.info("- %s", reason)
                signal_logger.info("--------------------------------------------------------")
                if live_trading is not None:
                    try:
                        order_id = await asyncio.to_thread(
                            live_trading.execute,
                            decision.signal,
                            trade.price,
                            timestamp,
                            binance_snapshot.candle_close_time_ms
                            if binance_snapshot is not None
                            else None,
                        )
                        if order_id:
                            signal_logger.info(
                                "REAL %s market order submitted to Kraken (order ID %s); "
                                "waiting for confirmed fills.",
                                decision.signal,
                                order_id,
                            )
                            reconciliation = await asyncio.to_thread(
                                live_trading.poll_pending_order
                            )
                            if reconciliation:
                                signal_logger.info("%s", reconciliation)
                    except (OSError, RuntimeError, ValueError) as exc:
                        signal_logger.error("Could not submit/reconcile live order: %s", exc)
                    checkpoint(store, history, simulation, live_trading)
                    result = None
                else:
                    result = simulation.execute(decision.signal, trade.price, timestamp)
                if result and not result["ok"]:
                    signal_logger.error("Simulation could not apply %s signal: %s", decision.signal, result["message"])
                elif result and result["side"] == "BUY":
                    assert binance_snapshot is not None
                    simulation.record_entry_candle(binance_snapshot.candle_close_time_ms)
                    signal_logger.info("SIMULATION: BUY (local virtual portfolio only).")
                    position = result["position"]
                    if result["cash_limited"]:
                        signal_logger.info(
                            "Position size was limited by available virtual cash: "
                            "target notional %.2f USDT, funded notional %.2f USDT.",
                            result["target_notional_usdt"],
                            result["notional_usdt"],
                        )
                    signal_logger.info(
                        "Virtual position #%d opened: %.8f BTC at %.8f USDT "
                        "(notional %.2f USDT; cost including fee %.2f USDT; "
                        "estimated fee %.5f USDT); open positions %d/%d.",
                        int(position["position_id"]),
                        result["amount"],
                        result["price"],
                        result["notional_usdt"],
                        result["allocation_usdt"],
                        result["fee"],
                        simulation.position_count,
                        config.max_open_positions,
                    )
                elif result and result["side"] == "SELL":
                    pnl = result["pnl"]
                    signal_logger.info("SIMULATION: SELL (local virtual portfolio only).")
                    for closed_trade in result["trades"]:
                        signal_logger.info(
                            "Closed position #%d: entry %.8f | exit %.8f | "
                            "amount %.8f BTC | net P/L %+.8f USDT.",
                            int(closed_trade["position_id"]),
                            closed_trade["entry_price"],
                            result["price"],
                            closed_trade["amount"],
                            closed_trade["pnl"],
                        )
                    signal_logger.info(
                        "Combined simulated net P/L for this exit: %+.8f USDT", pnl
                    )
                    print_statistics(stats, simulation, trade.price)
                if live_trading is None:
                    checkpoint(store, history, simulation, live_trading)
            positions = (
                live_trading.position_count if live_trading is not None
                else simulation.position_count
            )
            has_position = (
                live_trading.has_position if live_trading is not None
                else simulation.has_position
            )
            signal_logger.signal(timestamp, trade.price, decision.signal,
                                 " ".join(decision.reasons),
                                 f"LONG {positions}/{config.max_open_positions}"
                                 if has_position else "NONE",
                                 pnl)
            publish_dashboard()

            if time.monotonic() - last_checkpoint >= 30:
                checkpoint(store, history, simulation, live_trading)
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
            checkpoint(store, history, simulation, live_trading)
            if live_trading is None:
                print_statistics(stats, simulation, last_price)
                log_simulated_wallet(
                    signal_logger, stats, simulation, last_price, "FINAL SIMULATED wallet"
                )
            else:
                live_trading.save()
                print(f"\n{live_trading.summary(last_price)}")
                signal_logger.info("%s", live_trading.summary(last_price))
            if dashboard is not None:
                dashboard.close()
            dashboard_status_task.cancel()
            try:
                await dashboard_status_task
            except asyncio.CancelledError:
                pass
            dashboard_task.cancel()
            try:
                await dashboard_task
            except asyncio.CancelledError:
                pass
            for handler in list(signal_logger.logger.handlers):
                handler.close()
                signal_logger.logger.removeHandler(handler)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Kraken market signal bot with simulation and optional live trading"
    )
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("config.ini"),
                        help="Path to INI configuration (defaults to this folder's config.ini)")
    parser.add_argument(
        "--mode",
        choices=("simulation", "real"),
        default="simulation",
        help="simulation (default) or real Kraken Spot market orders",
    )
    args = parser.parse_args()
    try:
        config = load_config(args.config)
        asyncio.run(run(config, args.mode))
    except KeyboardInterrupt:
        print("\nShutdown requested; local simulation state has been saved.")
    except Exception as exc:
        logging.getLogger("kraken_signal_bot").exception("Fatal startup/runtime error: %s", exc)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
