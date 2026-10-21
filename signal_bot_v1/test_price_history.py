from __future__ import annotations

import unittest

from models import MarketTrade
from price_history import PriceHistory


class PriceHistoryTests(unittest.TestCase):
    def test_older_snapshot_samples_are_merged_before_saved_live_samples(self) -> None:
        history = PriceHistory(
            limit=10,
            saved_samples=[
                {"price": 103.0, "timestamp_ms": 3000, "trade_id": "live-3"}
            ],
            saved_ids=["live-3"],
        )

        added_older = history.add(
            MarketTrade(101.0, 1000, "snapshot-1", is_snapshot=True)
        )
        added_middle = history.add(
            MarketTrade(102.0, 2000, "snapshot-2", is_snapshot=True)
        )

        self.assertTrue(added_older)
        self.assertTrue(added_middle)
        self.assertEqual(history.prices, [101.0, 102.0, 103.0])

    def test_live_trade_older_than_latest_sample_is_rejected(self) -> None:
        history = PriceHistory(
            limit=10,
            saved_samples=[
                {"price": 103.0, "timestamp_ms": 3000, "trade_id": "live-3"}
            ],
            saved_ids=["live-3"],
        )

        added = history.add(MarketTrade(101.0, 1000, "out-of-order-live"))

        self.assertFalse(added)
        self.assertEqual(history.prices, [103.0])
        self.assertEqual(history.rejected_out_of_order, 1)

    def test_duplicate_trade_is_counted(self) -> None:
        history = PriceHistory(
            limit=10,
            saved_samples=[
                {"price": 103.0, "timestamp_ms": 3000, "trade_id": "existing"}
            ],
            saved_ids=["existing"],
        )

        added = history.add(MarketTrade(103.0, 3000, "existing"))

        self.assertFalse(added)
        self.assertEqual(history.rejected_duplicates, 1)

    def test_snapshot_history_respects_sample_limit(self) -> None:
        history = PriceHistory(limit=2, saved_samples=[], saved_ids=[])
        history.add(MarketTrade(1.0, 1000, "snapshot-1", is_snapshot=True))
        history.add(MarketTrade(2.0, 2000, "snapshot-2", is_snapshot=True))
        history.add(MarketTrade(3.0, 3000, "snapshot-3", is_snapshot=True))

        self.assertEqual(history.prices, [2.0, 3.0])


if __name__ == "__main__":
    unittest.main()
