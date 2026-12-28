from __future__ import annotations

import asyncio
from collections import Counter
import json
import logging
import math
import time
from datetime import datetime
from typing import Any, AsyncIterator
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import websockets
from websockets.asyncio.client import ClientConnection

from config import BotConfig
from models import MarketTrade


PUBLIC_WS_URL = "wss://ws.kraken.com/v2"
PUBLIC_REST_URL = "https://api.kraken.com/0/public"


class KrakenDataFeed:
    """Read-only Kraken Spot V2 market-data feed."""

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

    @property
    def ws_symbol(self) -> str:
        return self.config.pair.replace("-", "/")

    @property
    def rest_symbol(self) -> str:
        base, quote = self.config.pair.split("-", 1)
        return f"{'XBT' if base == 'BTC' else base}{quote}"

    def diagnostics(self) -> dict[str, Any]:
        now = time.monotonic()
        return {
            "connection_state": self.connection_state,
            "connection_attempts": self.connection_attempts,
            "websocket_frames": self.message_counts["websocket_frames"],
            "last_ws_event": self.last_ws_event,
            "last_ws_age_seconds": (
                None if self.last_ws_message_monotonic is None
                else max(0.0, now - self.last_ws_message_monotonic)
            ),
            "last_trade_update_age_seconds": (
                None if self.last_trade_update_monotonic is None
                else max(0.0, now - self.last_trade_update_monotonic)
            ),
            "last_close_code": self.last_close_code,
            "last_close_reason": self.last_close_reason,
            "latest_ticker_price": self.latest_ticker_price,
            "ticker_age_seconds": (
                None if self.latest_ticker_received_monotonic is None
                else max(0.0, now - self.latest_ticker_received_monotonic)
            ),
            "message_counts": dict(self.message_counts),
            "event_counts": dict(self.event_counts),
        }

    def _parse_trade(self, raw: dict[str, Any], is_snapshot: bool = False) -> MarketTrade:
        price = float(raw["price"])
        trade_id = str(raw["trade_id"])
        timestamp = str(raw["timestamp"])
        parsed_time = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        timestamp_ms = int(parsed_time.timestamp() * 1000)
        if not math.isfinite(price) or price <= 0 or timestamp_ms < 0 or not trade_id:
            raise ValueError("Invalid trade price, timestamp, or identifier")
        return MarketTrade(price=price, timestamp_ms=timestamp_ms, trade_id=trade_id,
                           is_snapshot=is_snapshot)

    def _parse_rest_trade(self, raw: list[Any], is_snapshot: bool = False) -> MarketTrade:
        if not isinstance(raw, list) or len(raw) < 7:
            raise ValueError("Invalid Kraken REST trade row")
        price = float(raw[0])
        timestamp_ms = int(float(raw[2]) * 1000)
        trade_id = str(raw[6])
        if not math.isfinite(price) or price <= 0 or timestamp_ms < 0 or not trade_id:
            raise ValueError("Invalid trade price, timestamp, or identifier")
        return MarketTrade(price=price, timestamp_ms=timestamp_ms, trade_id=trade_id,
                           is_snapshot=is_snapshot)

    async def _heartbeat(self, connection: ClientConnection) -> None:
        while True:
            await asyncio.sleep(self.config.heartbeat_seconds)
            await connection.send(json.dumps({"method": "ping", "req_id": int(time.time())}))

    async def _receive_json(self, connection: ClientConnection) -> dict[str, Any]:
        raw = await asyncio.wait_for(connection.recv(), timeout=30)
        self.message_counts["websocket_frames"] += 1
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        try:
            message = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError, TypeError) as exc:
            self.message_counts["malformed_frames"] += 1
            raise ValueError("Kraken sent malformed JSON") from exc
        if not isinstance(message, dict):
            self.message_counts["malformed_frames"] += 1
            raise ValueError("Kraken sent a non-object WebSocket message")
        event = str(message.get("channel", message.get("method", "<missing>")))
        self.event_counts[event] += 1
        self.last_ws_event = event
        self.last_ws_message_monotonic = time.monotonic()
        return message

    def _fetch_history(self) -> list[MarketTrade]:
        params = urlencode({"pair": self.rest_symbol, "count": 1000, "assetVersion": 1})
        request = Request(
            f"{PUBLIC_REST_URL}/Trades?{params}",
            headers={"User-Agent": "Kraken-Signal-Bot/1.0"},
            method="GET",
        )
        try:
            with urlopen(request, timeout=20) as response:
                body = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise RuntimeError(f"Kraken trade-history request failed with HTTP {exc.code}") from exc
        except URLError as exc:
            raise RuntimeError(f"Could not connect to Kraken: {exc.reason}") from exc

        if not isinstance(body, dict):
            raise RuntimeError("Kraken returned an invalid trade-history response")
        errors = body.get("error", [])
        if errors:
            raise RuntimeError(f"Kraken trade-history request failed: {errors}")
        result = body.get("result")
        if not isinstance(result, dict):
            raise RuntimeError("Kraken trade-history response omitted result")
        rows = next((value for key, value in result.items() if key != "last"), None)
        if not isinstance(rows, list):
            raise RuntimeError("Kraken trade-history response omitted trades")

        parsed: list[MarketTrade] = []
        for row in rows:
            try:
                parsed.append(self._parse_rest_trade(row, is_snapshot=True))
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                self.message_counts["invalid_history_rows"] += 1
                self.logger.warning("Ignoring invalid Kraken trade in history: %s", exc)
        parsed.sort(key=lambda trade: (trade.timestamp_ms, trade.trade_id))
        self.message_counts["history_rows_parsed"] += len(parsed)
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
            status = await asyncio.wait_for(self._receive_json(connection), timeout=15)
            if status.get("channel") != "status":
                raise RuntimeError(f"Expected Kraken status event, got: {status}")
            status_rows = status.get("data", [])
            if not isinstance(status_rows, list) or not status_rows:
                raise RuntimeError("Kraken status event omitted engine state")
            if status_rows[0].get("system") != "online":
                raise RuntimeError(f"Kraken Spot engine is not online: {status_rows[0].get('system')}")

            self.connection_state = "connected"
            self.last_close_code = None
            self.last_close_reason = None
            self.logger.info("Kraken public WebSocket connection successful.")
            heartbeat = asyncio.create_task(self._heartbeat(connection))
            try:
                await connection.send(json.dumps({
                    "method": "subscribe",
                    "params": {
                        "channel": "trade",
                        "symbol": [self.ws_symbol],
                        "snapshot": True,
                    },
                    "req_id": 1,
                }))

                subscribed = False
                pending_snapshot: list[dict[str, Any]] = []
                while not subscribed:
                    message = await asyncio.wait_for(self._receive_json(connection), timeout=20)
                    if message.get("method") == "subscribe" and message.get("success") is False:
                        raise RuntimeError(f"Kraken rejected trade subscription: {message.get('error')}")
                    result = message.get("result")
                    if message.get("method") == "subscribe" and isinstance(result, dict):
                        if result.get("channel") == "trade" and result.get("symbol") == self.ws_symbol:
                            subscribed = True
                    if message.get("channel") == "trade" and message.get("type") == "snapshot":
                        pending_snapshot.append(message)

                history = await asyncio.to_thread(self._fetch_history)
                self.logger.info("Kraken returned %d public history trades; seeding indicator history.", len(history))
                for trade in history:
                    yield trade

                for snapshot in pending_snapshot:
                    for raw in snapshot.get("data", []):
                        if not isinstance(raw, dict) or raw.get("symbol") != self.ws_symbol:
                            continue
                        try:
                            trade = self._parse_trade(raw, is_snapshot=True)
                            self.message_counts["trade_updates_parsed"] += 1
                            yield trade
                        except (KeyError, TypeError, ValueError, OverflowError) as exc:
                            self.message_counts["invalid_trade_updates"] += 1
                            self.logger.warning("Ignoring invalid Kraken snapshot trade: %s", exc)

                async for raw_message in connection:
                    try:
                        self.message_counts["websocket_frames"] += 1
                        message = json.loads(raw_message)
                        if not isinstance(message, dict):
                            self.message_counts["malformed_frames"] += 1
                            continue
                        event = str(message.get("channel", message.get("method", "<missing>")))
                        self.event_counts[event] += 1
                        self.last_ws_event = event
                        self.last_ws_message_monotonic = time.monotonic()
                        if message.get("channel") == "trade":
                            for raw in message.get("data", []):
                                if not isinstance(raw, dict) or raw.get("symbol") != self.ws_symbol:
                                    if isinstance(raw, dict):
                                        self.message_counts["other_pair_trade_messages"] += 1
                                    continue
                                self.message_counts["trade_updates_received"] += 1
                                self.last_trade_update_monotonic = time.monotonic()
                                try:
                                    trade = self._parse_trade(raw)
                                    self.message_counts["trade_updates_parsed"] += 1
                                    yield trade
                                except (KeyError, TypeError, ValueError, OverflowError) as exc:
                                    self.message_counts["invalid_trade_updates"] += 1
                                    self.logger.warning("Ignoring invalid Kraken live trade: %s", exc)
                        elif message.get("method") == "pong":
                            continue
                        elif message.get("success") is False:
                            self.logger.warning("Kraken WebSocket reported: %s", message)
                    except (json.JSONDecodeError, UnicodeDecodeError, TypeError) as exc:
                        self.message_counts["malformed_frames"] += 1
                        self.logger.warning("Ignoring malformed Kraken WebSocket message: %s", exc)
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
                raise ConnectionError("Kraken WebSocket stream ended")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.connection_state = "disconnected"
                diagnostics = self.diagnostics()
                self.logger.error(
                    "Kraken WebSocket connection lost or invalid: %s | diagnostics: "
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
                    diagnostics["last_close_code"], diagnostics["last_close_reason"],
                )
                await asyncio.sleep(self.config.reconnect_seconds)
