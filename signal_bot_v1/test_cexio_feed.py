from __future__ import annotations

import asyncio
import json
import logging
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from cexio_feed import CEXIODataFeed
from config import load_config


class CEXIOFeedReplyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.feed = CEXIODataFeed(
            load_config(Path(__file__).with_name("config.ini")),
            logging.getLogger("test_cexio_feed"),
        )
        self.connection = object()

    def test_wait_for_reply_skips_unrelated_messages(self) -> None:
        expected = {"oid": "request-1", "ok": "ok", "data": []}
        self.feed._receive_json = AsyncMock(side_effect=[
            {"e": "connected"},
            expected,
        ])

        result = asyncio.run(self.feed._wait_for_reply(self.connection, "request-1"))

        self.assertEqual(result, expected)

    def test_wait_for_subscription_retains_trades_received_before_ack(self) -> None:
        snapshot = {"e": "tradeHistorySnapshot", "data": {"pair": "BTC-USDT"}}
        update = {"e": "tradeUpdate", "data": {"pair": "BTC-USDT"}}
        self.feed._receive_json = AsyncMock(side_effect=[
            snapshot,
            update,
            {"oid": "subscription-1", "ok": "ok"},
        ])

        pending = asyncio.run(
            self.feed._wait_for_subscription(self.connection, "subscription-1")
        )

        self.assertEqual(pending, [snapshot, update])

    def test_wait_for_history_retains_live_updates_received_before_response(self) -> None:
        update = {"e": "tradeUpdate", "data": {"pair": "BTC-USDT"}}
        response = {
            "e": "get_trade_history",
            "oid": "history-1",
            "ok": "ok",
            "data": {"trades": []},
        }
        self.feed._receive_json = AsyncMock(side_effect=[update, response])

        result, pending = asyncio.run(
            self.feed._wait_for_trade_history(self.connection, "history-1")
        )

        self.assertEqual(result, response)
        self.assertEqual(pending, [update])

    def test_history_rows_are_parsed_oldest_first_as_snapshots(self) -> None:
        trades = [
            {"price": "102", "tradeId": "2000-0", "dateISO": "1970-01-01T00:00:02Z"},
            {"price": "101", "tradeId": "1000-0", "dateISO": "1970-01-01T00:00:01Z"},
        ]

        parsed = self.feed._parse_history_trades(trades)

        self.assertEqual([trade.price for trade in parsed], [101.0, 102.0])
        self.assertTrue(all(trade.is_snapshot for trade in parsed))
        self.assertEqual(
            self.feed.diagnostics()["message_counts"]["history_rows_parsed"], 2
        )

    def test_diagnostics_count_received_frames_and_events(self) -> None:
        connection = AsyncMock()
        connection.recv = AsyncMock(
            return_value=json.dumps({"e": "pong", "data": {}})
        )

        asyncio.run(self.feed._receive_json(connection))

        diagnostics = self.feed.diagnostics()
        self.assertEqual(diagnostics["websocket_frames"], 1)
        self.assertEqual(diagnostics["last_ws_event"], "pong")
        self.assertEqual(diagnostics["event_counts"], {"pong": 1})
        self.assertIsNotNone(diagnostics["last_ws_age_seconds"])

    def test_invalid_history_rows_are_counted(self) -> None:
        parsed = self.feed._parse_history_trades([{"price": "not-a-price"}])

        self.assertEqual(parsed, [])
        self.assertEqual(self.feed.diagnostics()["message_counts"]["invalid_history_rows"], 1)
        self.assertEqual(self.feed.diagnostics()["message_counts"]["history_rows_parsed"], 0)


if __name__ == "__main__":
    unittest.main()
