from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Callable

from config import BotConfig


GUI_REFRESH_SECONDS = 0.2
GUI_COUNTER_MAX = 1_000_000_000


def _local_time(value: object) -> str:
    if not isinstance(value, str):
        return "-"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def build_dashboard_snapshot(
    config: BotConfig,
    mode: str,
    state: dict[str, Any],
    current_price: float | None,
    price_timestamp_ms: int | None,
    connection: str,
    balances: dict[str, dict[str, str]] | None = None,
    last_signal: str = "HOLD",
    pending_order: bool = False,
) -> dict[str, Any]:
    quote = config.pair.split("-")[1]
    price_time = (
        datetime.fromtimestamp(price_timestamp_ms / 1000).astimezone().strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        if price_timestamp_ms is not None
        else "-"
    )
    open_positions = []
    open_pnl = 0.0
    for position in state.get("positions", []):
        amount = float(position["amount"])
        entry_price = float(position["entry_price"])
        entry_cost = float(position["entry_cost"])
        unrealized_pnl: float | None = None
        return_pct: float | None = None
        if current_price is not None:
            proceeds_after_estimated_exit_fee = (
                amount * current_price * (1 - config.fee_rate)
            )
            unrealized_pnl = proceeds_after_estimated_exit_fee - entry_cost
            return_pct = (
                (proceeds_after_estimated_exit_fee / entry_cost - 1) * 100
                if entry_cost > 0 else 0.0
            )
            open_pnl += unrealized_pnl
        open_positions.append({
            "id": int(position["position_id"]),
            "status": "OPEN",
            "opened": _local_time(position.get("entry_timestamp")),
            "closed": "-",
            "amount": amount,
            "entry_price": entry_price,
            "last_price": current_price,
            "pnl": unrealized_pnl,
            "return_pct": return_pct,
        })

    all_closed_trades = state.get("closed_trades", [])
    closed_pnls = [float(trade["pnl"]) for trade in all_closed_trades]
    closed_pnl = sum(closed_pnls)
    closed_positions = []
    for trade in reversed(all_closed_trades[-200:]):
        pnl = float(trade["pnl"])
        entry_cost = float(trade.get("entry_cost", 0.0))
        closed_positions.append({
            "id": int(trade["position_id"]),
            "status": "CLOSED",
            "opened": _local_time(trade.get("entry_timestamp")),
            "closed": _local_time(trade.get("exit_timestamp")),
            "amount": float(trade["amount"]),
            "entry_price": float(trade["entry_price"]),
            "last_price": float(trade["exit_price"]),
            "pnl": pnl,
            "return_pct": (pnl / entry_cost * 100) if entry_cost > 0 else None,
        })

    if mode == "simulation":
        cash = float(state["balance"])
        equity = cash + sum(
            float(position["amount"]) * current_price
            for position in state.get("positions", [])
        ) if current_price is not None else cash
        starting_balance = float(state.get("initial_balance", config.initial_balance))
        tracked_pnl = equity - starting_balance
        metrics = [
            ("Virtual cash", f"{cash:,.2f} {quote}"),
            ("Virtual equity", f"{equity:,.2f} {quote}"),
            ("Total P/L", f"{tracked_pnl:+,.2f} {quote}"),
        ]
    else:
        balance = (balances or {}).get(quote, {})
        try:
            available = (
                float(balance.get("balance", "0"))
                + float(balance.get("credit", "0"))
                - float(balance.get("credit_used", "0"))
                - float(balance.get("hold_trade", "0"))
            )
        except (TypeError, ValueError):
            available = None
        tracked_value = (
            sum(float(position["amount"]) for position in state.get("positions", []))
            * current_price
            if current_price is not None else None
        )
        tracked_pnl = closed_pnl + open_pnl
        metrics = [
            ("Available funds", f"{available:,.2f} {quote}" if available is not None else "Unavailable"),
            ("Tracked positions", f"{tracked_value:,.2f} {quote}" if tracked_value is not None else "Unavailable"),
            ("Total P/L", f"{tracked_pnl:+,.2f} {quote}"),
        ]

    wins = sum(pnl > 0 for pnl in closed_pnls)
    losses = sum(pnl < 0 for pnl in closed_pnls)
    win_rate = wins / len(closed_pnls) * 100 if closed_pnls else 0.0
    metrics.extend([
        ("Trades", str(len(closed_pnls))),
        ("Winning trades", str(wins)),
        ("Losing trades", str(losses)),
        ("Win rate", f"{win_rate:.1f}%"),
        ("Best trade", f"{max(closed_pnls):+,.2f} {quote}" if closed_pnls else "-"),
        ("Worst trade", f"{min(closed_pnls):+,.2f} {quote}" if closed_pnls else "-"),
    ])

    return {
        "mode": mode.upper(),
        "pair": config.pair.replace("-", "/"),
        "connection": connection.upper(),
        "price": current_price,
        "price_timestamp": price_time,
        "last_signal": last_signal,
        "pending_order": pending_order,
        "metrics": metrics,
        "tracked_pnl": tracked_pnl,
        "open_positions": open_positions,
        "closed_positions": closed_positions,
        "quote": quote,
    }


class PositionDashboard:
    def __init__(self, on_close: Callable[[], None]) -> None:
        self._on_close = on_close
        self._snapshot: dict[str, Any] | None = None
        self._last_rendered: dict[str, Any] | None = None
        self._running = False
        self._root: Any = None
        self._tk: Any = None
        self._status: Any = None
        self._counter_label: Any = None
        self._counter_value = 0
        self._market: Any = None
        self._metric_labels: list[tuple[Any, Any]] = []
        self._open_table: Any = None
        self._closed_table: Any = None

    def start(self) -> None:
        import tkinter as tk
        from tkinter import ttk

        self._tk = tk
        root = tk.Tk()
        self._root = root
        try:
            root.title("Kraken Trading Bot - Positions")
            root.geometry("1120x720")
            root.minsize(900, 560)
            root.configure(background="#101820")

            style = ttk.Style(root)
            style.theme_use("clam")
            style.configure("TFrame", background="#101820")
            style.configure(
                "TLabel",
                background="#101820",
                foreground="#e6edf3",
                font=("Segoe UI", 10),
            )
            style.configure(
                "Title.TLabel",
                font=("Segoe UI Semibold", 18),
                foreground="#ffffff",
            )
            style.configure(
                "Metric.TLabel",
                font=("Segoe UI Semibold", 14),
                foreground="#ffffff",
            )
            style.configure("Muted.TLabel", foreground="#9ba7b4")
            style.configure(
                "Treeview",
                background="#17232e",
                fieldbackground="#17232e",
                foreground="#e6edf3",
                rowheight=27,
                font=("Segoe UI", 9),
            )
            style.configure(
                "Treeview.Heading",
                background="#243443",
                foreground="#ffffff",
                font=("Segoe UI Semibold", 9),
            )
            style.map("Treeview", background=[("selected", "#245c78")])

            container = ttk.Frame(root, padding=18)
            container.pack(fill="both", expand=True)
            top = ttk.Frame(container)
            top.pack(fill="x")
            ttk.Label(
                top, text="Trading positions", style="Title.TLabel"
            ).pack(side="left")
            self._status = ttk.Label(top, text="Starting...", style="Muted.TLabel")
            self._status.pack(side="right")
            self._counter_label = ttk.Label(
                top, text="GUI alive: 0", style="Muted.TLabel"
            )
            self._counter_label.pack(side="right", padx=(0, 16))
            self._market = ttk.Label(
                container, text="Waiting for market data...", style="Muted.TLabel"
            )
            self._market.pack(anchor="w", pady=(6, 15))

            metric_rows = []
            for _ in range(2):
                row = ttk.Frame(container)
                row.pack(fill="x", pady=(0, 5))
                metric_rows.append(row)
            for index in range(9):
                row_index = 0 if index < 5 else 1
                card = ttk.Frame(metric_rows[row_index], padding=(10, 7))
                card.pack(
                    side="left",
                    fill="x",
                    expand=True,
                    padx=(0 if index % 5 == 0 else 6, 0),
                )
                title = ttk.Label(card, text="-", style="Muted.TLabel")
                title.pack(anchor="w")
                value = ttk.Label(card, text="-", style="Metric.TLabel")
                value.pack(anchor="w", pady=(3, 0))
                self._metric_labels.append((title, value))

            ttk.Label(
                container, text="OPEN POSITIONS", style="Muted.TLabel"
            ).pack(anchor="w", pady=(2, 6))
            self._open_table = ttk.Treeview(
                container,
                columns=("id", "status", "opened", "amount", "entry", "last", "pnl", "return"),
                show="headings",
                height=6,
            )
            self._configure_table(
                self._open_table,
                (
                    ("id", "Position", 90),
                    ("status", "Status", 80),
                    ("opened", "Opened", 165),
                    ("amount", "Size (BTC)", 125),
                    ("entry", "Entry price", 130),
                    ("last", "Current price", 130),
                    ("pnl", "Unrealized P/L", 140),
                    ("return", "Return", 100),
                ),
            )
            self._open_table.tag_configure("positive", foreground="#4ade80")
            self._open_table.tag_configure("negative", foreground="#fb7185")
            self._open_table.pack(fill="both", expand=False)

            ttk.Label(
                container,
                text="CLOSED POSITIONS / TRADE HISTORY",
                style="Muted.TLabel",
            ).pack(anchor="w", pady=(16, 6))
            self._closed_table = ttk.Treeview(
                container,
                columns=("id", "status", "opened", "closed", "amount", "entry", "exit", "pnl", "return"),
                show="headings",
                height=8,
            )
            self._configure_table(
                self._closed_table,
                (
                    ("id", "Position", 80),
                    ("status", "Status", 75),
                    ("opened", "Opened", 145),
                    ("closed", "Closed", 145),
                    ("amount", "Size (BTC)", 115),
                    ("entry", "Entry price", 115),
                    ("exit", "Exit price", 115),
                    ("pnl", "Realized P/L", 125),
                    ("return", "Return", 85),
                ),
            )
            self._closed_table.tag_configure("positive", foreground="#4ade80")
            self._closed_table.tag_configure("negative", foreground="#fb7185")
            self._closed_table.pack(fill="both", expand=True)
            root.protocol("WM_DELETE_WINDOW", self._close_window)
            self._running = True
            root.update_idletasks()
            root.update()
        except Exception:
            root.destroy()
            self._root = None
            raise

    def publish(self, snapshot: dict[str, Any]) -> None:
        self._snapshot = snapshot

    async def run(self, stop_event: asyncio.Event) -> None:
        try:
            while self._running and not stop_event.is_set():
                self._counter_label.configure(
                    text=f"GUI alive: {self._counter_value:,}"
                )
                self._counter_value = self._next_counter_value(
                    self._counter_value
                )
                if self._snapshot is not None and self._snapshot is not self._last_rendered:
                    self._render(self._snapshot)
                    self._last_rendered = self._snapshot
                self._root.update()
                await asyncio.sleep(GUI_REFRESH_SECONDS)
        except Exception:
            logging.getLogger("kraken_signal_bot").exception(
                "Position dashboard failed; stopping the bot."
            )
            self._on_close()

    @staticmethod
    def _next_counter_value(value: int) -> int:
        return 0 if value >= GUI_COUNTER_MAX else value + 1

    def close(self) -> None:
        if self._root is not None and self._running:
            self._running = False
            self._root.destroy()
            self._root = None

    def _render(self, snapshot: dict[str, Any]) -> None:
        price = snapshot["price"]
        price_text = (
            f"{price:,.2f} {snapshot['quote']}"
            if price is not None else "Waiting for first price"
        )
        mode_note = (
            "Simulation - virtual positions"
            if snapshot["mode"] == "SIMULATION"
            else "REAL TRADING - live Kraken orders"
        )
        self._market.configure(
            text=(
                f"{mode_note}  |  {snapshot['pair']} {price_text}  |  "
                f"price time: {snapshot['price_timestamp']}  |  "
                f"last signal: {snapshot['last_signal']}"
            )
        )
        pending_note = (
            "  |  ORDER PENDING - new orders paused"
            if snapshot["pending_order"] else ""
        )
        self._status.configure(
            text=f"Kraken feed: {snapshot['connection']}{pending_note}"
        )
        for (title_label, value_label), (title, value) in zip(
            self._metric_labels, snapshot["metrics"]
        ):
            title_label.configure(text=title)
            value_label.configure(text=value)
            value_label.configure(
                foreground=(
                    "#4ade80"
                    if title == "Total P/L" and snapshot["tracked_pnl"] >= 0
                    else "#fb7185"
                    if title == "Total P/L"
                    else "#ffffff"
                )
            )
        self._replace_rows(
            self._open_table, snapshot["open_positions"], snapshot["quote"], False
        )
        self._replace_rows(
            self._closed_table,
            snapshot["closed_positions"],
            snapshot["quote"],
            True,
        )

    def _close_window(self) -> None:
        if self._snapshot is not None and self._snapshot["mode"] == "REAL":
            from tkinter import messagebox

            if not messagebox.askyesno(
                "Stop live trading?",
                "Closing this window will stop the bot and its automatic position "
                "monitoring. Any open real positions will remain open on Kraken. "
                "Continue?",
                parent=self._root,
            ):
                return
        self._running = False
        self._on_close()
        self._root.destroy()
        self._root = None

    @staticmethod
    def _configure_table(
        table: Any, columns: tuple[tuple[str, str, int], ...]
    ) -> None:
        for key, label, width in columns:
            table.heading(key, text=label)
            table.column(key, width=width, minwidth=65, anchor="center", stretch=True)

    @staticmethod
    def _replace_rows(
        table: Any,
        positions: list[dict[str, Any]],
        quote: str,
        closed: bool,
    ) -> None:
        table.delete(*table.get_children())
        for position in positions:
            pnl = position["pnl"]
            return_pct = position["return_pct"]
            values = [
                f"Position {position['id']}",
                position["status"],
                position["opened"],
            ]
            if closed:
                values.append(position["closed"])
            values.extend([
                f"{position['amount']:.8f}",
                f"{position['entry_price']:,.2f}",
                f"{position['last_price']:,.2f}" if position["last_price"] is not None else "-",
                f"{pnl:+,.2f} {quote}" if pnl is not None else "Waiting for price",
                f"{return_pct:+.2f}%" if return_pct is not None else "-",
            ])
            tag = "positive" if pnl is not None and pnl >= 0 else "negative"
            table.insert("", "end", values=values, tags=(tag,))
