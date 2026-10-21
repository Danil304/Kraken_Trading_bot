from __future__ import annotations

from typing import Any


class Statistics:
    def summarize(self, state: dict[str, Any], current_price: float | None) -> dict[str, float | int]:
        trades = state["closed_trades"]
        pnls = [float(trade["pnl"]) for trade in trades]
        balance = float(state["balance"])
        positions = state.get("positions", [])
        legacy_position = state.get("position")
        btc_amount = sum(float(position["amount"]) for position in positions)
        if legacy_position:
            btc_amount += float(legacy_position["amount"])
        equity = balance + btc_amount * (current_price or 0.0)
        wins = sum(pnl > 0 for pnl in pnls)
        losses = sum(pnl < 0 for pnl in pnls)
        return {
            "starting_balance": float(state["initial_balance"]),
            "cash_balance": balance,
            "current_balance": equity,
            "total_pnl": equity - float(state["initial_balance"]),
            "trades": len(pnls),
            "winning_trades": wins,
            "losing_trades": losses,
            "win_rate": (wins / len(pnls) * 100.0) if pnls else 0.0,
            "best_trade": max(pnls) if pnls else 0.0,
            "worst_trade": min(pnls) if pnls else 0.0,
        }
