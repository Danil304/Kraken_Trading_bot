from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from config import BotConfig
from models import StrategyDecision


class Simulation:
    """Virtual portfolio only. This class has no exchange client or network methods."""

    def __init__(self, config: BotConfig, state: dict[str, Any]) -> None:
        self.config = config
        state.setdefault("initial_balance", config.initial_balance)
        state.setdefault("balance", config.initial_balance)
        state.setdefault("position", None)
        state.setdefault("closed_trades", [])
        if float(state["initial_balance"]) != config.initial_balance:
            raise ValueError("Initial balance differs from saved simulation; keep config consistent or reset data/simulation_state.json")
        self.state = state

    @property
    def has_position(self) -> bool:
        return self.state["position"] is not None

    def execute(self, signal: str, price: float, timestamp: datetime) -> dict[str, Any] | None:
        stamp = timestamp.astimezone(timezone.utc).isoformat()
        if signal == "BUY" and not self.has_position:
            quantity = self.config.position_size_usdt / price
            gross_cost = quantity * price
            fee = gross_cost * self.config.fee_rate
            total_cost = gross_cost + fee
            if total_cost > float(self.state["balance"]):
                return {"ok": False, "message": "Not enough virtual quote balance to open the configured position."}
            self.state["balance"] = float(self.state["balance"]) - total_cost
            self.state["position"] = {
                "amount": quantity,
                "entry_price": price,
                "entry_cost": total_cost,
                "entry_fee": fee,
                "entry_timestamp": stamp,
            }
            return {"ok": True, "side": "BUY", "amount": quantity, "price": price, "fee": fee, "pnl": None}

        if signal == "SELL" and self.has_position:
            position = self.state["position"]
            quantity = float(position["amount"])
            gross_proceeds = quantity * price
            fee = gross_proceeds * self.config.fee_rate
            net_proceeds = gross_proceeds - fee
            pnl = net_proceeds - float(position["entry_cost"])
            trade = {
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
            self.state["position"] = None
            return {"ok": True, "side": "SELL", "amount": quantity, "price": price, "fee": fee, "pnl": pnl, "trade": trade}
        return None

    def net_return_pct(self, price: float) -> float:
        if not self.has_position:
            raise ValueError("Cannot calculate return without an open simulated position")
        position = self.state["position"]
        quantity = float(position["amount"])
        entry_cost = float(position["entry_cost"])
        net_proceeds = quantity * price * (1 - self.config.fee_rate)
        return (net_proceeds / entry_cost - 1) * 100

    def apply_exit_policy(self, decision: StrategyDecision, price: float) -> StrategyDecision:
        if not self.has_position:
            return decision

        return_pct = self.net_return_pct(price)
        if return_pct <= -self.config.stop_loss_pct:
            return StrategyDecision("SELL", (
                f"Stop-loss triggered: estimated net return {return_pct:.3f}% "
                f"(limit -{self.config.stop_loss_pct:.3f}% after configured fees).",
            ))
        if return_pct >= self.config.take_profit_pct:
            return StrategyDecision("SELL", (
                f"Take-profit target reached: estimated net return {return_pct:.3f}% "
                f"(target {self.config.take_profit_pct:.3f}% after configured fees).",
            ))
        if decision.signal == "SELL":
            return StrategyDecision("HOLD", (
                *decision.reasons,
                f"Bearish SELL signal ignored: exit policy waits for +"
                f"{self.config.take_profit_pct:.3f}% take profit or -"
                f"{self.config.stop_loss_pct:.3f}% stop loss; current estimated "
                f"net return is {return_pct:.3f}%.",
            ))
        return decision

    def current_equity(self, price: float | None) -> float:
        position = self.state.get("position")
        marked_value = float(position["amount"]) * price if position and price is not None else 0.0
        return float(self.state["balance"]) + marked_value
