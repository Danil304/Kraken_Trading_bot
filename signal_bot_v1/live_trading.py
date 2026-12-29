from __future__ import annotations

import json
import math
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import BotConfig
from kraken_account import KrakenAccountClient
from models import StrategyDecision


class LiveTrading:
    """Tracks and executes only this bot's real Kraken Spot positions."""

    FINAL_ORDER_STATUSES = {"closed", "canceled", "cancelled", "expired"}
    MAX_OPEN_LOSING_POSITIONS = 3

    def __init__(
        self, config: BotConfig, client: KrakenAccountClient, state_file: Path
    ) -> None:
        self.config = config
        self.client = client
        self.state_file = state_file
        self.state: dict[str, Any] = {
            "version": 1,
            "positions": [],
            "closed_trades": [],
            "last_entry_candle_time_ms": None,
            "next_position_id": 1,
            "next_userref": int(time.time()),
            "pending_order": None,
            "samples": [],
            "trade_ids": [],
        }
        self._pending_exit_ids: list[int] = []
        self._next_poll_at = 0.0
        self.balances: dict[str, dict[str, str]] = {}
        if state_file.exists():
            loaded = json.loads(state_file.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict) or loaded.get("version") != 1:
                raise ValueError(f"Unsupported live-trading state at {state_file}")
            if not isinstance(loaded.get("positions"), list):
                raise ValueError("Live-trading positions must be a list.")
            if not isinstance(loaded.get("closed_trades"), list):
                raise ValueError("Live-trading closed_trades must be a list.")
            if not isinstance(loaded.get("samples", []), list):
                raise ValueError("Live-trading samples must be a list.")
            if not isinstance(loaded.get("trade_ids", []), list):
                raise ValueError("Live-trading trade_ids must be a list.")
            pending = loaded.get("pending_order")
            if pending is not None and not isinstance(pending, dict):
                raise ValueError("Live-trading pending_order must be an object or null.")
            self.state.update(loaded)

    def save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = self.state_file.with_suffix(self.state_file.suffix + ".tmp")
        temporary_path.write_text(
            json.dumps(self.state, indent=2, allow_nan=False), encoding="utf-8"
        )
        os.replace(temporary_path, self.state_file)

    @property
    def positions(self) -> list[dict[str, Any]]:
        return self.state["positions"]

    @property
    def position_count(self) -> int:
        return len(self.positions)

    @property
    def has_position(self) -> bool:
        return bool(self.positions)

    @property
    def can_open_position(self) -> bool:
        return self.position_count < self.config.max_open_positions

    def can_open_position_at(self, price: float) -> bool:
        if not self.can_open_position:
            return False

        returns = [
            self.net_return_pct(price, position) for position in self.positions
        ]
        if sum(return_pct < 0 for return_pct in returns) >= self.MAX_OPEN_LOSING_POSITIONS:
            return False
        if self.position_count >= self.MAX_OPEN_LOSING_POSITIONS:
            return all(return_pct > 0 for return_pct in returns)
        return True

    @property
    def has_pending_order(self) -> bool:
        return self.state["pending_order"] is not None

    def entry_allowed_on_candle(self, candle_close_time_ms: int) -> bool:
        return self.state["last_entry_candle_time_ms"] != candle_close_time_ms

    def refresh_balances(self) -> dict[str, dict[str, str]]:
        self.balances = self.client.get_extended_balances()
        return self.balances

    def available_quote_balance(self, refresh: bool = False) -> float:
        if refresh or not self.balances:
            self.refresh_balances()
        quote = self.config.pair.split("-")[1]
        amounts = self.balances.get(quote)
        if amounts is None:
            return 0.0
        balance = float(amounts.get("balance", "0"))
        credit = float(amounts.get("credit", "0"))
        credit_used = float(amounts.get("credit_used", "0"))
        hold_trade = float(amounts.get("hold_trade", "0"))
        available = balance + credit - credit_used - hold_trade
        if not math.isfinite(available):
            raise RuntimeError(f"Kraken returned an invalid available {quote} balance.")
        return max(0.0, available)

    def net_return_pct(self, price: float, position: dict[str, Any]) -> float:
        amount = float(position["amount"])
        entry_cost = float(position["entry_cost"])
        net_proceeds = amount * price * (1 - self.config.fee_rate)
        return (net_proceeds / entry_cost - 1) * 100

    def apply_exit_policy(
        self, decision: StrategyDecision, price: float
    ) -> StrategyDecision:
        self._pending_exit_ids = []
        if self.has_pending_order:
            return StrategyDecision(
                "HOLD",
                (*decision.reasons, "Waiting for the previous Kraken order to settle."),
            )

        triggered: list[tuple[dict[str, Any], float, str]] = []
        for position in self.positions:
            return_pct = self.net_return_pct(price, position)
            if return_pct <= -self.config.stop_loss_pct + 1e-9:
                triggered.append((position, return_pct, "Stop-loss"))
            elif return_pct >= self.config.take_profit_pct - 1e-9:
                triggered.append((position, return_pct, "Take-profit"))

        if triggered:
            reasons = []
            for position, return_pct, trigger in triggered:
                position_id = int(position["position_id"])
                self._pending_exit_ids.append(position_id)
                if trigger == "Stop-loss":
                    reasons.append(
                        f"Position {position_id} stop-loss triggered: estimated net return "
                        f"{return_pct:.3f}% (limit -{self.config.stop_loss_pct:.3f}% after fees)."
                    )
                else:
                    reasons.append(
                        f"Position {position_id} take-profit reached: estimated net return "
                        f"{return_pct:.3f}% (target {self.config.take_profit_pct:.3f}% after fees)."
                    )
            return StrategyDecision("SELL", tuple(reasons))

        if decision.signal == "SELL" and self.has_position:
            returns = ", ".join(
                f"position {int(position['position_id'])}: "
                f"{self.net_return_pct(price, position):.3f}%"
                for position in self.positions
            )
            return StrategyDecision(
                "HOLD",
                (*decision.reasons,
                 "Bearish SELL signal ignored: live exits wait for the configured "
                 "take-profit or stop-loss on each position; current estimated "
                 f"net returns: {returns}."),
            )
        return decision

    def execute(
        self,
        signal: str,
        price: float,
        timestamp: datetime,
        candle_close_time_ms: int | None = None,
    ) -> str | None:
        if self.has_pending_order:
            raise RuntimeError("Cannot submit an order while another Kraken order is pending.")
        if signal == "BUY":
            if not self.can_open_position_at(price):
                raise RuntimeError(
                    "A new live position is blocked by the open-position "
                    "or losing-position limit."
                )
            if candle_close_time_ms is None or not self.entry_allowed_on_candle(
                candle_close_time_ms
            ):
                raise RuntimeError("A live entry is not allowed on this Binance candle.")
            available = self.available_quote_balance(refresh=True)
            affordable_notional = available / (1 + self.config.fee_rate)
            desired_notional = available * self.config.position_fraction
            notional = min(
                self.config.max_position_usdt,
                max(self.config.min_position_usdt, desired_notional),
                affordable_notional,
            )
            if notional + 1e-9 < self.config.min_position_usdt:
                raise RuntimeError(
                    f"Available quote balance cannot fund the minimum "
                    f"{self.config.min_position_usdt:.2f} USDT live position plus estimated fees."
                )
            userref = self._next_userref()
            self.state["pending_order"] = {
                "side": "buy",
                "userref": userref,
                "txid": None,
                "notional": notional,
                "candle_close_time_ms": candle_close_time_ms,
                "timestamp": timestamp.astimezone(timezone.utc).isoformat(),
            }
            self.save()
            txid = self.client.add_market_order(
                self._kraken_pair(), "buy", notional, userref, volume_in_quote=True
            )
        elif signal == "SELL":
            selected = set(self._pending_exit_ids)
            exit_positions = [
                position for position in self.positions
                if int(position["position_id"]) in selected
            ]
            if not exit_positions:
                return None
            amount = sum(float(position["amount"]) for position in exit_positions)
            amount = math.floor(amount * 100_000_000) / 100_000_000
            if amount <= 0:
                raise RuntimeError("Cannot submit a live sell order for zero BTC.")
            remaining_to_sell = amount
            requested_positions = []
            for position in exit_positions:
                position_amount = min(
                    float(position["amount"]),
                    remaining_to_sell,
                )
                if position_amount > 0:
                    requested_positions.append({
                        "position_id": int(position["position_id"]),
                        "amount": position_amount,
                    })
                    remaining_to_sell -= position_amount
            userref = self._next_userref()
            self.state["pending_order"] = {
                "side": "sell",
                "userref": userref,
                "txid": None,
                "requested_positions": requested_positions,
                "timestamp": timestamp.astimezone(timezone.utc).isoformat(),
            }
            self.save()
            txid = self.client.add_market_order(
                self._kraken_pair(), "sell", amount, userref
            )
        else:
            return None

        pending = self.state["pending_order"]
        pending["txid"] = txid
        self.save()
        return txid

    def poll_pending_order(self) -> str | None:
        pending = self.state["pending_order"]
        if pending is None:
            return None
        if time.monotonic() < self._next_poll_at:
            return None
        self._next_poll_at = time.monotonic() + 1.0
        orders = self.client.get_orders(
            txid=pending["txid"],
            userref=None if pending["txid"] else int(pending["userref"]),
        )
        if not orders:
            return "Kraken has not returned the pending order yet; new orders remain disabled."
        order = orders.get(pending["txid"]) if pending["txid"] else next(iter(orders.values()))
        if order is None:
            return "Kraken did not return the tracked order; new orders remain disabled."
        status = str(order.get("status", "")).lower()
        if status not in self.FINAL_ORDER_STATUSES:
            return f"Kraken order remains {status or 'unconfirmed'}; new orders remain disabled."

        filled = self._order_number(order, "vol_exec", allow_zero=True)
        cost = self._order_number(order, "cost", allow_zero=True)
        fee = self._order_number(order, "fee", allow_zero=True)
        average_price = self._order_number(order, "price", allow_zero=True)
        if filled > 0 and average_price <= 0:
            average_price = cost / filled
        if filled > 0 and (cost <= 0 or average_price <= 0):
            raise RuntimeError("Kraken returned incomplete fill data; live state was not changed.")

        result = None
        if pending["side"] == "buy" and filled > 0:
            result = self._record_buy_fill(
                pending, filled, cost, fee, average_price
            )
        elif pending["side"] == "sell" and filled > 0:
            result = self._record_sell_fill(pending, filled, cost, fee, average_price)
        self.state["pending_order"] = None
        self.save()
        if result is None:
            return f"Kraken order finished with status {status} and no executed volume."
        return result

    def summary(self, current_price: float | None) -> str:
        available = self.available_quote_balance()
        marked = (
            sum(float(position["amount"]) for position in self.positions) * current_price
            if current_price is not None else 0.0
        )
        return (
            f"REAL wallet | available {available:.2f} "
            f"{self.config.pair.split('-')[1]} | tracked BTC value {marked:.2f} "
            f"{self.config.pair.split('-')[1]} | open positions "
            f"{self.position_count}/{self.config.max_open_positions}."
        )

    def _record_buy_fill(
        self,
        pending: dict[str, Any],
        amount: float,
        cost: float,
        fee: float,
        price: float,
    ) -> str:
        position_id = int(self.state["next_position_id"])
        self.state["next_position_id"] = position_id + 1
        position = {
            "position_id": position_id,
            "amount": amount,
            "entry_price": price,
            "entry_cost": cost + fee,
            "entry_fee": fee,
            "entry_timestamp": pending["timestamp"],
        }
        self.positions.append(position)
        self.state["last_entry_candle_time_ms"] = pending["candle_close_time_ms"]
        self.save()
        return (
            f"REAL BUY filled: position #{position_id}, {amount:.8f} BTC "
            f"at average {price:.8f}; cost plus fee {cost + fee:.4f}."
        )

    def _record_sell_fill(
        self,
        pending: dict[str, Any],
        amount: float,
        cost: float,
        fee: float,
        price: float,
    ) -> str:
        requested = pending["requested_positions"]
        requested_total = sum(float(item["amount"]) for item in requested)
        if amount > requested_total + 1e-8:
            raise RuntimeError("Kraken reported more filled BTC than this bot requested to sell.")
        remaining_to_allocate = amount
        realized_pnl = 0.0
        for index, item in enumerate(requested):
            position = next(
                (
                    candidate for candidate in self.positions
                    if int(candidate["position_id"]) == int(item["position_id"])
                ),
                None,
            )
            if position is None:
                raise RuntimeError("A tracked live position disappeared before its sell completed.")
            position_amount = float(position["amount"])
            requested_amount = float(item["amount"])
            sold_amount = (
                remaining_to_allocate
                if index == len(requested) - 1
                else min(amount * requested_amount / requested_total, remaining_to_allocate)
            )
            sold_amount = min(sold_amount, position_amount)
            remaining_to_allocate -= sold_amount
            if sold_amount <= 0:
                continue
            fraction = sold_amount / position_amount
            proceeds = cost * sold_amount / amount
            exit_fee = fee * sold_amount / amount
            entry_cost = float(position["entry_cost"]) * fraction
            pnl = proceeds - exit_fee - entry_cost
            realized_pnl += pnl
            self.state["closed_trades"].append({
                "position_id": int(position["position_id"]),
                "entry_timestamp": position["entry_timestamp"],
                "exit_timestamp": datetime.now(timezone.utc).isoformat(),
                "amount": sold_amount,
                "entry_price": float(position["entry_price"]),
                "exit_price": price,
                "entry_cost": entry_cost,
                "exit_fee": exit_fee,
                "pnl": pnl,
            })
            position["amount"] = max(0.0, position_amount - sold_amount)
            position["entry_cost"] = max(0.0, float(position["entry_cost"]) - entry_cost)
            position["entry_fee"] = max(
                0.0, float(position.get("entry_fee", 0.0)) * (1 - fraction)
            )
            if position["amount"] <= 1e-12:
                self.positions.remove(position)
        self.save()
        return (
            f"REAL SELL filled: {amount:.8f} BTC at average {price:.8f}; "
            f"realized P/L {realized_pnl:+.4f} "
            f"{self.config.pair.split('-')[1]}."
        )

    def _next_userref(self) -> int:
        userref = int(self.state["next_userref"])
        self.state["next_userref"] = userref + 1
        if self.state["next_userref"] > 2_147_483_647:
            self.state["next_userref"] = 1
        return userref

    def _kraken_pair(self) -> str:
        base, quote = self.config.pair.split("-")
        if base == "BTC":
            base = "XBT"
        return f"{base}{quote}"

    @staticmethod
    def _order_number(
        order: dict[str, Any], field: str, allow_zero: bool = False
    ) -> float:
        try:
            value = float(order.get(field, 0))
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"Kraken returned invalid order {field}.") from exc
        if not math.isfinite(value) or value < 0 or (not allow_zero and value <= 0):
            if allow_zero and value == 0:
                return 0.0
            raise RuntimeError(f"Kraken returned invalid order {field}.")
        return value
