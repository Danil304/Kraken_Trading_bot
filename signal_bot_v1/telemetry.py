from __future__ import annotations

import csv
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class DailyLogHandler(logging.Handler):
    def __init__(self, directory: Path) -> None:
        super().__init__()
        self.directory = directory
        self.current_date: str | None = None
        self.stream = None

    def emit(self, record: logging.LogRecord) -> None:
        try:
            now = datetime.now().astimezone()
            date_string = now.strftime("%Y-%m-%d")
            if date_string != self.current_date:
                if self.stream:
                    self.stream.close()
                self.directory.mkdir(parents=True, exist_ok=True)
                self.stream = (self.directory / f"trading_bot_{date_string}.log").open("a", encoding="utf-8")
                self.current_date = date_string
            self.stream.write(self.format(record) + "\n")
            self.stream.flush()
        except Exception:
            self.handleError(record)

    def close(self) -> None:
        if self.stream:
            self.stream.close()
            self.stream = None
        super().close()


class SignalLogger:
    CSV_FIELDS = ("timestamp", "price", "signal", "reason", "position", "simulated_pnl")

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.logger = logging.getLogger("kraken_signal_bot")
        self.logger.setLevel(logging.INFO)
        self.logger.propagate = False
        self.logger.handlers.clear()
        formatter = logging.Formatter("[%(asctime)s] %(levelname)s: %(message)s", datefmt="%H:%M:%S")
        console = logging.StreamHandler()
        console.setFormatter(formatter)
        daily = DailyLogHandler(directory)
        daily.setFormatter(formatter)
        session_time = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S_%f")
        self.session_log_path = directory / f"trading_bot_session_{session_time}.log"
        session = logging.FileHandler(self.session_log_path, encoding="utf-8")
        session.setFormatter(formatter)
        self.logger.addHandler(console)
        self.logger.addHandler(daily)
        self.logger.addHandler(session)
        self.csv_path = directory / "signals.csv"
        if not self.csv_path.exists() or self.csv_path.stat().st_size == 0:
            with self.csv_path.open("w", newline="", encoding="utf-8") as file:
                csv.DictWriter(file, fieldnames=self.CSV_FIELDS).writeheader()

    def info(self, message: str, *args: Any) -> None:
        self.logger.info(message, *args)

    def warning(self, message: str, *args: Any) -> None:
        self.logger.warning(message, *args)

    def error(self, message: str, *args: Any) -> None:
        self.logger.error(message, *args)

    def signal(self, timestamp: datetime, price: float, signal: str, reason: str, position: str, pnl: float | None) -> None:
        row: dict[str, Any] = {
            "timestamp": timestamp.astimezone(timezone.utc).isoformat(),
            "price": f"{price:.8f}",
            "signal": signal,
            "reason": reason,
            "position": position,
            "simulated_pnl": "" if pnl is None else f"{pnl:.8f}",
        }
        with self.csv_path.open("a", newline="", encoding="utf-8") as file:
            csv.DictWriter(file, fieldnames=self.CSV_FIELDS).writerow(row)
