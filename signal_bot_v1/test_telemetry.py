from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from telemetry import SignalLogger


class SessionLogTests(unittest.TestCase):
    def test_creates_unique_per_run_log_and_records_messages(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            logger = SignalLogger(Path(temporary_directory))
            try:
                self.assertTrue(
                    re.fullmatch(
                        r"trading_bot_session_\d{8}_\d{6}_\d{6}\.log",
                        logger.session_log_path.name,
                    )
                )
                self.assertTrue(logger.session_log_path.exists())

                logger.info("session log test message")

                self.assertIn(
                    "session log test message",
                    logger.session_log_path.read_text(encoding="utf-8"),
                )
            finally:
                for handler in list(logger.logger.handlers):
                    handler.close()
                    logger.logger.removeHandler(handler)


if __name__ == "__main__":
    unittest.main()
