from __future__ import annotations

import asyncio
import json
import logging
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from config import load_config
from kraken_feed import KrakenDataFeed


class KrakenFeedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.feed = KrakenDataFeed(
            load_config(Path(__file__).with_name("config.ini")),
            logging.getLogger("test_kraken_feed"),
        )

    def test_default_pair_maps_to_v2_and_rest_symbols(self) -> None:
        self.assertEqual(self.feed.ws_symbol, "BTC/USDT")
        self.assertEqual(self.feed.rest_symbol, "XBTUSDT")

    def test_v2_trade_is_parsed_as_market_trade(self) -> None:
        trade = self.feed._parse_trade({
            "symbol": "BTC/USDT",
            "side": "buy",
            "qty": 0.01,
            "price": 48000.5,
            "trade_id": 123,
            "timestamp": "2026-12-28T12:00:00.123456Z",
        })

        self.assertEqual(trade.price, 48000.5)
        self.assertEqual(trade.trade_id, "123")
        self.assertFalse(trade.is_snapshot)

    def test_v2_snapshot_trade_is_marked_as_snapshot(self) -> None:
        trade = self.feed._parse_trade({
            "symbol": "BTC/USDT",
            "price": 48000,
            "trade_id": 124,
            "timestamp": "2026-12-28T12:00:01Z",
        }, is_snapshot=True)

        self.assertTrue(trade.is_snapshot)

    def test_rest_trade_is_parsed_oldest_first(self) -> None:
        trades = [
            ["48001.0", "0.1", 1798459546.1511745, "b", "l", "", 123826797],
            ["48000.0", "0.2", 1798459545.6098256, "s", "l", "", 123826796],
        ]

        parsed = sorted(
            (self.feed._parse_rest_trade(row, is_snapshot=True) for row in trades),
            key=lambda trade: (trade.timestamp_ms, trade.trade_id),
        )

        self.assertEqual([trade.trade_id for trade in parsed], ["123826796", "123826797"])
        self.assertTrue(all(trade.is_snapshot for trade in parsed))

    def test_receive_json_counts_status_frames(self) -> None:
        connection = AsyncMock()
        connection.recv = AsyncMock(return_value=json.dumps({
            "channel": "status",
            "type": "update",
            "data": [{"system": "online", "api_version": "v2"}],
        }))

        message = asyncio.run(self.feed._receive_json(connection))

        self.assertEqual(message["channel"], "status")
        self.assertEqual(self.feed.diagnostics()["event_counts"], {"status": 1})


if __name__ == "__main__":
    unittest.main()
