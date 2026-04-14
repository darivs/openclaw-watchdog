"""Tests for openclaw-watchdog topic routing and tg_send."""

import importlib
import json
import os
import sys
import unittest
from unittest.mock import patch, MagicMock

# Prevent side effects during import — watchdog reads env at module level
# so we patch env vars BEFORE importing
TEST_ENV = {
    "TELEGRAM_BOT_TOKEN": "test-token-123",
    "TELEGRAM_CHAT_ID": "-100999",
    "TELEGRAM_TOPIC_ID": "1000",
    "TELEGRAM_TOPIC_MAINTENANCE": "2240",
    "TELEGRAM_TOPIC_UPDATES": "4115",
    "TELEGRAM_TOPIC_WATCHDOG": "4044",
    "OLLAMA_CONTAINER": "test-ollama",
    "OLLAMA_MODEL": "test-model",
}


def _import_watchdog(env_overrides=None, env_remove=None):
    """Import/reimport watchdog with given env vars.

    env_overrides: dict of vars to set (merged onto TEST_ENV defaults)
    env_remove: list of var names to remove from the final env
    """
    env = {**TEST_ENV, **(env_overrides or {})}
    for key in (env_remove or []):
        env.pop(key, None)
    with patch.dict(os.environ, env, clear=True):
        if "watchdog" in sys.modules:
            del sys.modules["watchdog"]
        return importlib.import_module("watchdog")


class TestTopicRouting(unittest.TestCase):
    """Test that TELEGRAM_TOPICS resolves correctly from env vars."""

    def test_all_topics_set(self):
        """Each topic gets its own ID when all env vars are set."""
        wd = _import_watchdog()
        self.assertEqual(wd.TELEGRAM_TOPICS["maintenance"], 2240)
        self.assertEqual(wd.TELEGRAM_TOPICS["updates"], 4115)
        self.assertEqual(wd.TELEGRAM_TOPICS["watchdog"], 4044)

    def test_fallback_to_default_topic(self):
        """When topic-specific vars are 0/empty, fall back to TELEGRAM_TOPIC_ID."""
        wd = _import_watchdog({
            "TELEGRAM_TOPIC_MAINTENANCE": "0",
            "TELEGRAM_TOPIC_UPDATES": "",
            "TELEGRAM_TOPIC_WATCHDOG": "0",
        })
        self.assertEqual(wd.TELEGRAM_TOPICS["maintenance"], 1000)
        self.assertEqual(wd.TELEGRAM_TOPICS["updates"], 1000)
        self.assertEqual(wd.TELEGRAM_TOPICS["watchdog"], 1000)

    def test_partial_override(self):
        """Only overridden topics use their own ID, rest fall back."""
        wd = _import_watchdog({
            "TELEGRAM_TOPIC_MAINTENANCE": "0",
            "TELEGRAM_TOPIC_UPDATES": "4115",
            "TELEGRAM_TOPIC_WATCHDOG": "0",
        })
        self.assertEqual(wd.TELEGRAM_TOPICS["maintenance"], 1000)
        self.assertEqual(wd.TELEGRAM_TOPICS["updates"], 4115)
        self.assertEqual(wd.TELEGRAM_TOPICS["watchdog"], 1000)

    def test_no_topic_env_at_all(self):
        """When no topic env vars exist, everything goes to TELEGRAM_TOPIC_ID."""
        wd = _import_watchdog(env_remove=[
            "TELEGRAM_TOPIC_MAINTENANCE",
            "TELEGRAM_TOPIC_UPDATES",
            "TELEGRAM_TOPIC_WATCHDOG",
        ])
        for topic in ("maintenance", "updates", "watchdog"):
            self.assertEqual(wd.TELEGRAM_TOPICS[topic], 1000)


class TestTgSend(unittest.TestCase):
    """Test tg_send routes messages to the correct topic."""

    @classmethod
    def setUpClass(cls):
        cls.wd = _import_watchdog()

    @patch("urllib.request.urlopen")
    def test_send_to_maintenance(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        self.wd.tg_send("test health alert")

        call_args = mock_urlopen.call_args
        req = call_args[0][0]
        body = json.loads(req.data)
        self.assertEqual(body["message_thread_id"], 2240)
        self.assertEqual(body["text"], "test health alert")

    @patch("urllib.request.urlopen")
    def test_send_to_updates(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        self.wd.tg_send("new update available", topic="updates")

        body = json.loads(mock_urlopen.call_args[0][0].data)
        self.assertEqual(body["message_thread_id"], 4115)

    @patch("urllib.request.urlopen")
    def test_send_to_watchdog(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        self.wd.tg_send("watchdog started", topic="watchdog")

        body = json.loads(mock_urlopen.call_args[0][0].data)
        self.assertEqual(body["message_thread_id"], 4044)

    @patch("urllib.request.urlopen")
    def test_unknown_topic_falls_back_to_maintenance(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        self.wd.tg_send("something", topic="nonexistent")

        body = json.loads(mock_urlopen.call_args[0][0].data)
        self.assertEqual(body["message_thread_id"], 2240)

    def test_no_token_returns_false(self):
        wd = _import_watchdog({"TELEGRAM_BOT_TOKEN": ""})
        result = wd.tg_send("test")
        self.assertFalse(result)

    @patch("urllib.request.urlopen")
    def test_payload_structure(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        self.wd.tg_send("hello *bold*", topic="updates", parse_mode="MarkdownV2")

        req = mock_urlopen.call_args[0][0]
        self.assertIn("test-token-123", req.full_url)
        body = json.loads(req.data)
        self.assertEqual(body["chat_id"], "-100999")
        self.assertEqual(body["parse_mode"], "MarkdownV2")
        self.assertEqual(body["text"], "hello *bold*")

    @patch("urllib.request.urlopen", side_effect=Exception("network error"))
    def test_network_error_returns_false(self, mock_urlopen):
        result = self.wd.tg_send("test")
        self.assertFalse(result)


if __name__ == "__main__":
    unittest.main()
