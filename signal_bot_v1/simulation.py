from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from config import BotConfig
from models import StrategyDecision


class Simulation:
    """Virtual portfolio only. This class has no exchange client or network methods."""

    MAX_OPEN_LOSING_POSITIONS = 3

    def __init__(self, config: BotConfig, state: dict[str, Any]) -> None:
        self.config = config
        state.setdefault("initial_balance", config.initial_balance)
        state.setdefault("balance", config.initial_balance)
        if "positions" not in state:
            legacy_position = state.pop("position", None)
            state["positions"] = [legacy_position] if legacy_position is not None else []
        elif state.get("position") is not None:
            raise ValueError("Simulation state contains both legacy and current position data.")
        state.pop("position", None)
        state.setdefault("closed_trades", [])
        state.setdefault("last_entry_candle_time_ms", None)
        state["version"] = 2

        saved_initial_balance = float(state["initial_balance"])
        if saved_initial_balance > config.initial_balance:
            raise ValueError(
                "Configured initial balance is lower than the saved simulation balance; "
                "increase it or back up and reset the simulation state."
            )
        self.migrated_initial_balance_delta = config.initial_balance - saved_initial_balance
        if self.migrated_initial_balance_delta:
            state["balance"] = float(state["balance"]) + self.migrated_initial_balance_delta
            state["initial_balance"] = config.initial_balance

        positions = state["positions"]
        if not isinstance(positions, list):
            raise ValueError("Stored simulated positions must be a list.")
        for index, position in enumerate(positions, start=1):
            if not isinstance(position, dict):
                raise ValueError("Stored simulated position must be an object.")
            position.setdefault("position_id", index)
        minimum_next_id = max(
            (int(position["position_id"]) for position in positions), default=0
        ) + 1
        state["next_position_id"] = max(
            int(state.get("next_position_id", minimum_next_id)), minimum_next_id
        )
        self.state = state
        self._pending_exit_ids: list[int] = []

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

    def entry_allowed_on_candle(self, candle_close_time_ms: int) -> bool:
        return self.state.get("last_entry_candle_time_ms") != candle_close_time_ms

    def record_entry_candle(self, candle_close_time_ms: int) -> None:
        self.state["last_entry_candle_time_ms"] = candle_close_time_ms

    def execute(
        self,
        signal: str,
        price: float,
        timestamp: datetime,
    ) -> dict[str, Any] | None:
        stamp = timestamp.astimezone(timezone.utc).isoformat()
        if signal == "BUY":
            if not self.can_open_position_at(price):
                return {
                    "ok": False,
                    "message": (
                        "A new simulated position is blocked by the open-position "
                        "or losing-position limit."
                    ),
                }
            available_balance = float(self.state["balance"])
            target_notional = self.current_equity(price) * self.config.position_fraction
            gross_notional = min(
                target_notional,
                available_balance / (1 + self.config.fee_rate),
            )
            if gross_notional <= 0:
                return {
                    "ok": False,
                    "message": "No virtual quote balance is available to open a simulated position.",
                }
            quantity = gross_notional / price
            gross_cost = quantity * price
            fee = gross_cost * self.config.fee_rate
            total_cost = gross_cost + fee
            self.state["balance"] = max(0.0, available_balance - total_cost)
            position_id = int(self.state["next_position_id"])
            self.state["next_position_id"] = position_id + 1
            position = {
                "position_id": position_id,
                "amount": quantity,
                "entry_price": price,
                "entry_cost": total_cost,
                "entry_fee": fee,
                "entry_timestamp": stamp,
            }
            self.positions.append(position)
            return {
                "ok": True,
                "side": "BUY",
                "position": position,
                "amount": quantity,
                "price": price,
                "fee": fee,
                "notional_usdt": gross_cost,
                "allocation_usdt": total_cost,
                "target_notional_usdt": target_notional,
                "cash_limited": gross_notional < target_notional,
                "pnl": None,
            }

        if signal == "SELL" and self._pending_exit_ids:
            exit_ids = set(self._pending_exit_ids)
            self._pending_exit_ids = []
            trades = []
            for position in list(self.positions):
                if int(position["position_id"]) not in exit_ids:
                    continue
                quantity = float(position["amount"])
                gross_proceeds = quantity * price
                fee = gross_proceeds * self.config.fee_rate
                net_proceeds = gross_proceeds - fee
                pnl = net_proceeds - float(position["entry_cost"])
                trade = {
                    "position_id": int(position["position_id"]),
                    "entry_timestamp": position["entry_timestamp"],
                    "exit_timestamp": stamp,
                    "amount": quantity,
                    "entry_price": float(position["entry_price"]),
                    "exit_price": price,
                    "entry_cost": float(position["entry_cost"]),
                    "exit_fee": fee,
                    "pnl": pnl,
                }
                self.state["balance"] = float(self.state["balance"]) + net_proceeds
                self.state["closed_trades"].append(trade)
                trades.append(trade)
                self.positions.remove(position)
            if not trades:
                return None
            return {
                "ok": True,
                "side": "SELL",
                "amount": sum(float(trade["amount"]) for trade in trades),
                "price": price,
                "fee": sum(float(trade["exit_fee"]) for trade in trades),
                "pnl": sum(float(trade["pnl"]) for trade in trades),
                "trades": trades,
            }
        return None

    def net_return_pct(self, price: float, position: dict[str, Any] | None = None) -> float:
        if position is None:
            if not self.has_position:
                raise ValueError("Cannot calculate return without an open simulated position")
            position = self.positions[0]
        quantity = float(position["amount"])
        entry_cost = float(position["entry_cost"])
        net_proceeds = quantity * price * (1 - self.config.fee_rate)
        return (net_proceeds / entry_cost - 1) * 100

    def apply_exit_policy(self, decision: StrategyDecision, price: float) -> StrategyDecision:
        self._pending_exit_ids = []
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
            return StrategyDecision("HOLD", (
                *decision.reasons,
                f"Bearish SELL signal ignored: exits wait for the configured take-profit "
                f"or stop-loss on each position; current estimated net returns: {returns}.",
            ))
        return decision

    def current_equity(self, price: float | None) -> float:
        marked_value = (
            sum(float(position["amount"]) for position in self.positions) * price
            if price is not None else 0.0
        )
        return float(self.state["balance"]) + marked_value
