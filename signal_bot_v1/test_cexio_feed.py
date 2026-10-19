from __future__ import annotations

import asyncio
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


if __name__ == "__main__":
    unittest.main()
