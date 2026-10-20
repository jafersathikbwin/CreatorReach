"""Shared test helpers: isolated temporary database + settings."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from src import config, database


class DbTestCase(unittest.TestCase):
    """Each test gets a fresh SQLite file and clean settings."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._saved_env = dict(os.environ)
        os.environ["DATABASE_PATH"] = str(Path(self._tmp.name) / "test.db")
        for key in ("GROQ_API_KEYS", "YOUTUBE_API_KEY", "SMTP_HOST", "SMTP_EMAIL", "SMTP_PASSWORD"):
            os.environ.pop(key, None)
        config.reload_settings()
        database._INITIALIZED.clear()
        self.addCleanup(self._restore)

    def _restore(self) -> None:
        os.environ.clear()
        os.environ.update(self._saved_env)
        config.reload_settings()
        database._INITIALIZED.clear()


def make_lead(channel_id: str = "UC1", **overrides):
    lead = {
        "channel_id": channel_id,
        "channel_name": f"Channel {channel_id}",
        "subscriber_count": 50_000,
        "avg_views": 10_000,
        "total_views": 1_500_000,
        "email": f"{channel_id.lower()}@example.org",
        "country": "US",
        "lead_score": 100,
        "priority": "B",
        "has_monetization": 0,
        "description": "We make SaaS reviews and software tutorials.",
    }
    lead.update(overrides)
    return lead
