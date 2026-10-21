from __future__ import annotations

import asyncio
from collections import Counter
import json
import logging
import math
import time
import uuid
from datetime import datetime
from typing import Any, AsyncIterator

import websockets
from websockets.asyncio.client import ClientConnection

from config import BotConfig
from models import MarketTrade


PUBLIC_WS_URL = "wss://trade.cex.io/api/spot/ws-public"


class CEXIODataFeed:
    """Read-only connection to the documented CEX.IO public Spot WebSocket."""

    def __init__(self, config: BotConfig, logger: logging.Logger) -> None:
        self.config = config
        self.logger = logger
        self.connection_state = "disconnected"
        self.connection_attempts = 0
        self.message_counts: Counter[str] = Counter()
        self.event_counts: Counter[str] = Counter()
        self.last_ws_event: str | None = None
        self.last_ws_message_monotonic: float | None = None
        self.last_trade_update_monotonic: float | None = None
        self.last_close_code: int | None = None
        self.last_close_reason: str | None = None
        self.latest_ticker_price: float | None = None
        self.latest_ticker_received_monotonic: float | None = None

    def diagnostics(self) -> dict[str, Any]:
        now = time.monotonic()
        return {
            "connection_state": self.connection_state,
            "connection_attempts": self.connection_attempts,
            "websocket_frames": self.message_counts["websocket_frames"],
            "last_ws_event": self.last_ws_event,
            "last_ws_age_seconds": (
                None
                if self.last_ws_message_monotonic is None
                else max(0.0, now - self.last_ws_message_monotonic)
            ),
            "last_trade_update_age_seconds": (
                None
                if self.last_trade_update_monotonic is None
                else max(0.0, now - self.last_trade_update_monotonic)
            ),
            "last_close_code": self.last_close_code,
            "last_close_reason": self.last_close_reason,
            "latest_ticker_price": self.latest_ticker_price,
            "ticker_age_seconds": (
                None
                if self.latest_ticker_received_monotonic is None
                else max(0.0, now - self.latest_ticker_received_monotonic)
            ),
            "message_counts": dict(self.message_counts),
            "event_counts": dict(self.event_counts),
        }

    async def _heartbeat(self, connection: ClientConnection) -> None:
        while True:
            await asyncio.sleep(self.config.heartbeat_seconds)
            await connection.send(json.dumps({"e": "ping"}))

    async def _receive_json(self, connection: ClientConnection) -> dict[str, Any]:
        raw = await asyncio.wait_for(connection.recv(), timeout=30)
        self.message_counts["websocket_frames"] += 1
        if isinstance(raw, bytes):
            try:
                raw = raw.decode("utf-8")
            except UnicodeDecodeError:
                self.message_counts["malformed_frames"] += 1
                raise
        try:
            message = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            self.message_counts["malformed_frames"] += 1
            raise
        if not isinstance(message, dict):
            self.message_counts["malformed_frames"] += 1
            raise ValueError("CEX.IO sent a non-object WebSocket message")
        event = str(message.get("e", "<missing>"))
        self.event_counts[event] += 1
        self.last_ws_event = event
        self.last_ws_message_monotonic = time.monotonic()
        return message

    async def _wait_for_reply(self, connection: ClientConnection, oid: str) -> dict[str, Any]:
        async def receive_reply() -> dict[str, Any]:
            while True:
                message = await self._receive_json(connection)
                if message.get("oid") == oid:
                    if message.get("ok") != "ok":
                        raise RuntimeError(f"CEX.IO rejected {message.get('e')}: {message.get('error', message.get('data'))}")
                    return message
                if message.get("e") in ("error", "error_response"):
                    raise RuntimeError(f"CEX.IO API error: {message}")

        return await asyncio.wait_for(receive_reply(), timeout=20)

    async def _wait_for_subscription(
        self, connection: ClientConnection, oid: str
    ) -> list[dict[str, Any]]:
        async def receive_subscription() -> list[dict[str, Any]]:
            pending: list[dict[str, Any]] = []
            while True:
                message = await self._receive_json(connection)
                if message.get("oid") == oid:
                    if message.get("ok") != "ok":
                        raise RuntimeError(f"CEX.IO rejected trade subscription: {message.get('error', message.get('data'))}")
                    return pending
                if message.get("e") in ("tradeHistorySnapshot", "tradeUpdate"):
                    pending.append(message)
                elif message.get("e") in ("error", "error_response"):
                    raise RuntimeError(f"CEX.IO API error: {message}")

        return await asyncio.wait_for(receive_subscription(), timeout=20)

    async def _wait_for_trade_history(
        self, connection: ClientConnection, oid: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        async def receive_history() -> tuple[dict[str, Any], list[dict[str, Any]]]:
            pending: list[dict[str, Any]] = []
            while True:
                message = await self._receive_json(connection)
                if message.get("oid") == oid:
                    if message.get("ok") != "ok":
                        raise RuntimeError(
                            f"CEX.IO rejected trade-history request: "
                            f"{message.get('error', message.get('data'))}"
                        )
                    return message, pending
                if message.get("e") in ("tradeHistorySnapshot", "tradeUpdate"):
                    pending.append(message)
                elif message.get("e") in ("error", "error_response"):
                    raise RuntimeError(f"CEX.IO API error: {message}")

        return await asyncio.wait_for(receive_history(), timeout=20)

    @staticmethod
    def _parse_trade(raw: dict[str, Any], is_snapshot: bool = False) -> MarketTrade:
        price = float(raw["price"])
        trade_id = str(raw["tradeId"])
        date_iso = raw.get("dateISO")
        if date_iso:
            timestamp_ms = int(datetime.fromisoformat(str(date_iso).replace("Z", "+00:00")).timestamp() * 1000)
        else:
            timestamp_ms = int(trade_id.split("-", 1)[0])
        if not math.isfinite(price) or price <= 0 or timestamp_ms < 0 or not trade_id:
            raise ValueError("Invalid trade price, timestamp, or identifier")
        return MarketTrade(price=price, timestamp_ms=timestamp_ms, trade_id=trade_id, is_snapshot=is_snapshot)

    def _parse_history_trades(self, trades: Any) -> list[MarketTrade]:
        if not isinstance(trades, list):
            raise RuntimeError("CEX.IO trade history returned malformed trade data")
        parsed: list[MarketTrade] = []
        for item in trades:
            try:
                parsed.append(self._parse_trade(item, is_snapshot=True))
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                self.message_counts["invalid_history_rows"] += 1
                self.logger.warning("Ignoring invalid trade in history: %s", exc)
        self.message_counts["history_rows_parsed"] += len(parsed)
        parsed.sort(key=lambda trade: (trade.timestamp_ms, trade.trade_id))
        return parsed

    async def _connected_stream(self) -> AsyncIterator[MarketTrade]:
        self.connection_state = "connecting"
        async with websockets.connect(
            PUBLIC_WS_URL,
            open_timeout=15,
            close_timeout=5,
            ping_interval=None,
            max_size=1_048_576,
        ) as connection:
            connected = await asyncio.wait_for(self._receive_json(connection), timeout=15)
            if connected.get("e") != "connected":
                raise RuntimeError(f"Expected CEX.IO connected event, got: {connected}")
            self.connection_state = "connected"
            self.last_close_code = None
            self.last_close_reason = None
            self.logger.info("CEX.IO public WebSocket connection successful.")
            heartbeat = asyncio.create_task(self._heartbeat(connection))
            try:
                pair_oid = f"{uuid.uuid4().hex}_get_pairs_info"
                await connection.send(json.dumps({"e": "get_pairs_info", "oid": pair_oid, "data": {}}))
                pair_response = await self._wait_for_reply(connection, pair_oid)
                pairs = pair_response.get("data")
                if not isinstance(pairs, list):
                    raise RuntimeError("CEX.IO get_pairs_info returned malformed pair data")
                base, quote = self.config.pair.split("-", 1)
                available = any(
                    isinstance(item, dict) and item.get("base") == base and item.get("quote") == quote
                    for item in pairs
                )
                if not available:
                    raise RuntimeError(f"Configured market {self.config.pair} is not currently listed by CEX.IO public API")
                self.logger.info("CEX.IO confirms market %s is available.", self.config.pair)

                ticker_oid = f"{uuid.uuid4().hex}_get_ticker"
                await connection.send(json.dumps({
                    "e": "get_ticker",
                    "oid": ticker_oid,
                    "data": {"pairs": [self.config.pair]},
                }))
                try:
                    ticker_response = await self._wait_for_reply(connection, ticker_oid)
                    ticker_data = ticker_response.get("data", {}).get(self.config.pair, {})
                    ticker_price = float(ticker_data.get("last"))
                    if not math.isfinite(ticker_price) or ticker_price <= 0:
                        raise ValueError("ticker last price is not a positive finite number")
                    self.latest_ticker_price = ticker_price
                    self.latest_ticker_received_monotonic = time.monotonic()
                    self.logger.info("Initial public ticker: %s = %.8f USDT", self.config.pair.replace("-", "/"), ticker_price)
                except (AttributeError, TypeError, ValueError, RuntimeError, asyncio.TimeoutError) as exc:
                    self.logger.warning("Initial public ticker unavailable; waiting for trade updates: %s", exc)

                subscribe_oid = f"{uuid.uuid4().hex}_trade_subscribe"
                await connection.send(json.dumps({
                    "e": "trade_subscribe",
                    "oid": subscribe_oid,
                    "data": {"pair": self.config.pair},
                }))
                pending = await self._wait_for_subscription(connection, subscribe_oid)
                self.logger.info("Subscribed to public trades for %s; waiting for market data.", self.config.pair)

                async def emit_message(message: dict[str, Any]) -> AsyncIterator[MarketTrade]:
                    event = message.get("e")
                    data = message.get("data")
                    if event == "tradeUpdate":
                        self.message_counts["trade_updates_received"] += 1
                        self.last_trade_update_monotonic = time.monotonic()
                    if event == "tradeHistorySnapshot":
                        self.message_counts["history_snapshots_received"] += 1
                    if not isinstance(data, dict):
                        if event in ("tradeUpdate", "tradeHistorySnapshot"):
                            self.message_counts["malformed_trade_messages"] += 1
                        elif event not in ("pong", "connected"):
                            self.message_counts["ignored_messages"] += 1
                        return
                    if data.get("pair") != self.config.pair:
                        if event in ("tradeUpdate", "tradeHistorySnapshot"):
                            self.message_counts["other_pair_trade_messages"] += 1
                        return
                    if event == "tradeHistorySnapshot":
                        trades = data.get("trades", [])
                        try:
                            parsed = self._parse_history_trades(trades)
                        except RuntimeError as exc:
                            self.logger.warning("%s.", exc)
                            return
                        for trade in parsed:
                            yield trade
                    elif event == "tradeUpdate":
                        try:
                            trade = self._parse_trade(data)
                            self.message_counts["trade_updates_parsed"] += 1
                            yield trade
                        except (KeyError, TypeError, ValueError, OverflowError) as exc:
                            self.message_counts["invalid_trade_updates"] += 1
                            self.logger.warning("Ignoring invalid live trade: %s", exc)
                    elif event not in ("pong", "connected"):
                        self.message_counts["ignored_messages"] += 1

                for message in pending:
                    async for trade in emit_message(message):
                        yield trade

                history_oid = f"{uuid.uuid4().hex}_get_trade_history"
                await connection.send(json.dumps({
                    "e": "get_trade_history",
                    "oid": history_oid,
                    "data": {"pair": self.config.pair},
                }))
                history_response, history_pending = await self._wait_for_trade_history(
                    connection, history_oid
                )
                history_data = history_response.get("data")
                if not isinstance(history_data, dict):
                    raise RuntimeError("CEX.IO get_trade_history returned malformed response data")
                history_trades = self._parse_history_trades(history_data.get("trades"))
                self.logger.info(
                    "CEX.IO returned %d public history trades; seeding indicator history.",
                    len(history_trades),
                )
                for trade in history_trades:
                    yield trade
                for message in history_pending:
                    async for trade in emit_message(message):
                        yield trade

                async for raw_message in connection:
                    try:
                        self.message_counts["websocket_frames"] += 1
                        message = json.loads(raw_message)
                        if not isinstance(message, dict):
                            self.message_counts["malformed_frames"] += 1
                            self.logger.warning("Ignoring malformed WebSocket message (not an object).")
                            continue
                        event = str(message.get("e", "<missing>"))
                        self.event_counts[event] += 1
                        self.last_ws_event = event
                        self.last_ws_message_monotonic = time.monotonic()
                        if message.get("e") == "pong":
                            continue
                        if message.get("e") in ("error", "error_response"):
                            self.logger.warning("CEX.IO WebSocket reported: %s", message)
                            continue
                        async for trade in emit_message(message):
                            yield trade
                    except (json.JSONDecodeError, UnicodeDecodeError, TypeError) as exc:
                        self.message_counts["malformed_frames"] += 1
                        self.logger.warning("Ignoring malformed WebSocket message: %s", exc)
            finally:
                self.connection_state = "disconnected"
                self.last_close_code = connection.close_code
                self.last_close_reason = connection.close_reason
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass

    async def stream(self) -> AsyncIterator[MarketTrade]:
        while True:
            self.connection_attempts += 1
            try:
                async for trade in self._connected_stream():
                    yield trade
                raise ConnectionError("CEX.IO WebSocket stream ended")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.connection_state = "disconnected"
                diagnostics = self.diagnostics()
                self.logger.error(
                    "WebSocket connection lost or invalid: %s | diagnostics: "
                    "attempts=%d, frames=%d, last_event=%s, trade_updates=%d "
                    "(parsed=%d, invalid=%d), ignored=%d, other_pair=%d, "
                    "close_code=%s, close_reason=%s.",
                    exc,
                    diagnostics["connection_attempts"],
                    diagnostics["websocket_frames"],
                    diagnostics["last_ws_event"] or "none",
                    diagnostics["message_counts"].get("trade_updates_received", 0),
                    diagnostics["message_counts"].get("trade_updates_parsed", 0),
                    diagnostics["message_counts"].get("invalid_trade_updates", 0),
                    diagnostics["message_counts"].get("ignored_messages", 0),
                    diagnostics["message_counts"].get("other_pair_trade_messages", 0),
                    diagnostics["last_close_code"],
                    diagnostics["last_close_reason"] or "none",
                )
                self.logger.info("Reconnecting in %.0f seconds...", self.config.reconnect_seconds)
                await asyncio.sleep(self.config.reconnect_seconds)
