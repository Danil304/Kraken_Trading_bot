from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any


class StateStore:
    """Persists local simulation state only; it has no exchange connection."""

    def __init__(self, path: Path, initial_balance: float) -> None:
        self.path = path
        self.data: dict[str, Any] = {
            "version": 2,
            "balance": initial_balance,
            "positions": [],
            "last_entry_candle_time_ms": None,
            "closed_trades": [],
            "samples": [],
            "trade_ids": [],
        }
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if loaded.get("version") not in (1, 2):
                    raise ValueError("Unsupported simulation-state version")
                balance = float(loaded["balance"])
                if not math.isfinite(balance) or balance < 0:
                    raise ValueError("Stored simulated balance is invalid")
                if not isinstance(loaded.get("closed_trades", []), list):
                    raise ValueError("Stored closed_trades must be a list")
                if not isinstance(loaded.get("samples", []), list):
                    raise ValueError("Stored samples must be a list")
                if loaded.get("version") == 1:
                    legacy_position = loaded.pop("position", None)
                    loaded["positions"] = (
                        [legacy_position] if legacy_position is not None else []
                    )
                    loaded["last_entry_candle_time_ms"] = None
                    loaded["version"] = 2
                self.data.update(loaded)
            except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
                raise ValueError(f"Cannot load simulation state at {path}: {exc}") from exc

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary_path.write_text(
            json.dumps(self.data, indent=2, allow_nan=False), encoding="utf-8"
        )
        os.replace(temporary_path, self.path)
