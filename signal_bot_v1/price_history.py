from __future__ import annotations

import math
from collections import deque
from typing import Any

from models import MarketTrade


class PriceHistory:
    def __init__(self, limit: int, saved_samples: list[dict[str, Any]], saved_ids: list[str]) -> None:
        self.samples: deque[dict[str, Any]] = deque(maxlen=limit)
        self.trade_ids: deque[str] = deque(maxlen=max(limit, 5000))
        self._trade_id_set: set[str] = set()
        self.rejected_duplicates = 0
        self.rejected_out_of_order = 0
        for sample in saved_samples[-limit:]:
            try:
                price = float(sample["price"])
                timestamp_ms = int(sample["timestamp_ms"])
                trade_id = str(sample["trade_id"])
                if math.isfinite(price) and price > 0 and timestamp_ms >= 0:
                    self.samples.append({"price": price, "timestamp_ms": timestamp_ms, "trade_id": trade_id})
            except (KeyError, TypeError, ValueError):
                continue
        for trade_id in saved_ids[-max(limit, 5000):]:
            self._remember_id(str(trade_id))
        for sample in self.samples:
            self._remember_id(sample["trade_id"])

    def _remember_id(self, trade_id: str) -> None:
        if not trade_id or trade_id in self._trade_id_set:
            return
        if len(self.trade_ids) == self.trade_ids.maxlen:
            removed = self.trade_ids[0]
            self._trade_id_set.discard(removed)
        self.trade_ids.append(trade_id)
        self._trade_id_set.add(trade_id)

    def add(self, trade: MarketTrade) -> bool:
        if not math.isfinite(trade.price) or trade.price <= 0 or trade.timestamp_ms < 0:
            return False
        if trade.trade_id in self._trade_id_set:
            self.rejected_duplicates += 1
            return False
        sample = {
            "price": trade.price,
            "timestamp_ms": trade.timestamp_ms,
            "trade_id": trade.trade_id,
        }
        if trade.is_snapshot:
            samples = [*self.samples, sample]
            samples.sort(key=lambda item: (item["timestamp_ms"], item["trade_id"]))
            self.samples = deque(samples[-self.samples.maxlen :], maxlen=self.samples.maxlen)
        else:
            if self.samples and trade.timestamp_ms < self.samples[-1]["timestamp_ms"]:
                self.rejected_out_of_order += 1
                return False
            self.samples.append(sample)
        self._remember_id(trade.trade_id)
        return True

    @property
    def prices(self) -> list[float]:
        return [sample["price"] for sample in self.samples]

    @property
    def last_timestamp_ms(self) -> int | None:
        return self.samples[-1]["timestamp_ms"] if self.samples else None

    def export_samples(self) -> list[dict[str, Any]]:
        return list(self.samples)

    def export_trade_ids(self) -> list[str]:
        return list(self.trade_ids)
