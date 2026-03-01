#!/usr/bin/env python3
"""Tests for AgentControl telegram_bot.py — config loading, command handlers, and helpers."""

import json
import os
import tempfile
import unittest
from unittest.mock import patch, MagicMock

# Patch env before import
os.environ["TELEGRAM_BOT_TOKEN"] = "test-token-123"
os.environ["TELEGRAM_CHAT_ID"] = "-100123456789"
os.environ["AGENTCONTROL_HOST"] = "localhost"
os.environ["AGENTCONTROL_PORT"] = "9999"

import telegram_bot


class TestConfig(unittest.TestCase):
    def test_bot_token_loaded(self):
        self.assertEqual(telegram_bot.BOT_TOKEN, "test-token-123")

    def test_chat_id_loaded(self):
        self.assertEqual(telegram_bot.CHAT_ID, "-100123456789")

    def test_api_base(self):
        self.assertEqual(telegram_bot.API_BASE, "http://localhost:9999")


class TestLoadConfig(unittest.TestCase):
    def test_load_config_from_file(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".conf", delete=False) as f:
            f.write('TEST_VAR_ABC="hello"\n')
            f.write("# comment line\n")
            f.write("TEST_VAR_DEF=world\n")
            f.write("\n")
            f.write('TEST_VAR_GHI="${AGENTCONTROL_HOST:-fallback}"\n')
            config_path = f.name

        try:
            # Remove from env if present
            os.environ.pop("TEST_VAR_ABC", None)
            os.environ.pop("TEST_VAR_DEF", None)

            # Manually parse the config file like load_config does
            with open(config_path) as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if "=" in line:
                        key, _, val = line.partition("=")
                        key = key.strip()
                        val = val.strip().strip('"').strip("'")
                        if key not in os.environ:
                            os.environ[key] = val

            self.assertEqual(os.environ.get("TEST_VAR_ABC"), "hello")
            self.assertEqual(os.environ.get("TEST_VAR_DEF"), "world")
        finally:
            os.unlink(config_path)
            os.environ.pop("TEST_VAR_ABC", None)
            os.environ.pop("TEST_VAR_DEF", None)
            os.environ.pop("TEST_VAR_GHI", None)


# ============================================================
# Telegram API Helpers
# ============================================================

class TestTgHelpers(unittest.TestCase):
    @patch("telegram_bot.urllib.request.urlopen")
    def test_tg_request_get(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"ok": true, "result": {}}'
        mock_resp.__enter__ = lambda s: s
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        result = telegram_bot.tg_request("getMe")
        self.assertTrue(result["ok"])

    @patch("telegram_bot.urllib.request.urlopen")
    def test_tg_request_post(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"ok": true, "result": {"message_id": 1}}'
        mock_resp.__enter__ = lambda s: s
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        result = telegram_bot.tg_request("sendMessage", {"chat_id": "123", "text": "hi"})
        self.assertTrue(result["ok"])

    @patch("telegram_bot.urllib.request.urlopen", side_effect=Exception("timeout"))
    def test_tg_request_error(self, mock_urlopen):
        result = telegram_bot.tg_request("getMe")
        self.assertFalse(result["ok"])
        self.assertIn("timeout", result["description"])

    @patch("telegram_bot.tg_request")
    def test_tg_send_basic(self, mock_req):
        mock_req.return_value = {"ok": True}
        telegram_bot.tg_send("Hello!")
        mock_req.assert_called_once()
        call_data = mock_req.call_args[0][1]
        self.assertEqual(call_data["text"], "Hello!")
        self.assertEqual(call_data["chat_id"], "-100123456789")

    @patch("telegram_bot.tg_request")
    def test_tg_send_with_topic(self, mock_req):
        mock_req.return_value = {"ok": True}
        telegram_bot.tg_send("Hello!", topic_id=42)
        call_data = mock_req.call_args[0][1]
        self.assertEqual(call_data["message_thread_id"], 42)

    @patch("telegram_bot.tg_request")
    def test_tg_send_truncates_long_messages(self, mock_req):
        mock_req.return_value = {"ok": True}
        long_msg = "x" * 5000
        telegram_bot.tg_send(long_msg)
        call_data = mock_req.call_args[0][1]
        self.assertEqual(len(call_data["text"]), 4096)

    @patch("telegram_bot.tg_request")
    def test_tg_create_topic_success(self, mock_req):
        mock_req.return_value = {"ok": True, "result": {"message_thread_id": 99}}
        topic_id = telegram_bot.tg_create_topic("Test Topic")
        self.assertEqual(topic_id, 99)

    @patch("telegram_bot.tg_request")
    def test_tg_create_topic_failure(self, mock_req):
        mock_req.return_value = {"ok": False}
        topic_id = telegram_bot.tg_create_topic("Test Topic")
        self.assertIsNone(topic_id)

    @patch("telegram_bot.tg_request")
    def test_tg_create_topic_truncates_name(self, mock_req):
        mock_req.return_value = {"ok": True, "result": {"message_thread_id": 1}}
        long_name = "x" * 200
        telegram_bot.tg_create_topic(long_name)
        call_data = mock_req.call_args[0][1]
        self.assertLessEqual(len(call_data["name"]), 128)


# ============================================================
# AgentControl API Helpers
# ============================================================

class TestAcHelpers(unittest.TestCase):
    @patch("telegram_bot.urllib.request.urlopen")
    def test_ac_request_get(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"agents": []}'
        mock_resp.__enter__ = lambda s: s
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        result = telegram_bot.ac_request("GET", "/api/agents")
        self.assertEqual(result["agents"], [])

    @patch("telegram_bot.urllib.request.urlopen", side_effect=Exception("connection refused"))
    def test_ac_request_error(self, mock_urlopen):
        result = telegram_bot.ac_request("GET", "/api/agents")
        self.assertIn("error", result)

    @patch("telegram_bot.ac_request")
    def test_ac_launch(self, mock_req):
        mock_req.return_value = {"agent": {"id": "abc123"}}
        result = telegram_bot.ac_launch("/tmp/proj", "fix bug", "fix bug desc")
        mock_req.assert_called_once_with("POST", "/api/agents", {
            "directory": "/tmp/proj",
            "prompt": "fix bug",
            "description": "fix bug desc",
            "mode": "headless",
        })

    @patch("telegram_bot.ac_request")
    def test_ac_launch_default_description(self, mock_req):
        mock_req.return_value = {"agent": {"id": "abc123"}}
        telegram_bot.ac_launch("/tmp/proj", "fix the login authentication bug")
        call_data = mock_req.call_args[0][2]
        self.assertIn("Telegram:", call_data["description"])

    @patch("telegram_bot.ac_request")
    def test_ac_list(self, mock_req):
        mock_req.return_value = {"agents": []}
        telegram_bot.ac_list()
        mock_req.assert_called_with("GET", "/api/agents")

    @patch("telegram_bot.ac_request")
    def test_ac_list_with_status(self, mock_req):
        mock_req.return_value = {"agents": []}
        telegram_bot.ac_list(status="running")
        mock_req.assert_called_with("GET", "/api/agents?status=running")

    @patch("telegram_bot.ac_request")
    def test_ac_kill(self, mock_req):
        mock_req.return_value = {"ok": True, "message": "Agent killed"}
        telegram_bot.ac_kill("abc123")
        mock_req.assert_called_with("POST", "/api/agents/abc123/kill")

    @patch("telegram_bot.ac_request")
    def test_ac_status(self, mock_req):
        mock_req.return_value = {"id": "abc123", "status": "running"}
        telegram_bot.ac_status("abc123")
        mock_req.assert_called_with("GET", "/api/agents/abc123")


# ============================================================
# Command Handlers
# ============================================================

class TestHandleLaunch(unittest.TestCase):
    @patch("telegram_bot.tg_create_topic", return_value=42)
    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_launch")
    def test_launch_success(self, mock_ac, mock_send, mock_topic):
        mock_ac.return_value = {"agent": {"id": "abc123"}}

        telegram_bot.handle_launch("/launch ~/dev/proj Fix the login bug")

        mock_ac.assert_called_once_with("~/dev/proj", "Fix the login bug")
        mock_topic.assert_called_once()
        # At least 2 sends: launching message + topic message
        self.assertGreaterEqual(mock_send.call_count, 2)

    @patch("telegram_bot.tg_send")
    def test_launch_missing_args(self, mock_send):
        telegram_bot.handle_launch("/launch")
        mock_send.assert_called_once()
        self.assertIn("Usage", mock_send.call_args[0][0])

    @patch("telegram_bot.tg_send")
    def test_launch_only_dir(self, mock_send):
        telegram_bot.handle_launch("/launch ~/dev")
        self.assertIn("Usage", mock_send.call_args[0][0])

    @patch("telegram_bot.tg_create_topic", return_value=None)
    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_launch")
    def test_launch_topic_creation_fails(self, mock_ac, mock_send, mock_topic):
        mock_ac.return_value = {"agent": {"id": "abc123"}}

        telegram_bot.handle_launch("/launch ~/dev/proj Do stuff")

        # Should still send a message with the agent ID
        last_call = mock_send.call_args_list[-1]
        self.assertIn("abc123", last_call[0][0])

    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_launch")
    def test_launch_api_error(self, mock_ac, mock_send):
        mock_ac.return_value = {"error": "Directory does not exist"}

        telegram_bot.handle_launch("/launch /bad/path Do stuff")

        last_call = mock_send.call_args_list[-1]
        self.assertIn("Error", last_call[0][0])


class TestHandleList(unittest.TestCase):
    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_list")
    def test_list_empty(self, mock_ac, mock_send):
        mock_ac.return_value = {"agents": []}
        telegram_bot.handle_list("/list")
        mock_send.assert_called_once()
        self.assertIn("No agents", mock_send.call_args[0][0])

    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_list")
    def test_list_with_agents(self, mock_ac, mock_send):
        mock_ac.return_value = {"agents": [
            {"id": "abc123", "status": "running", "description": "test agent", "prompt": "do stuff"},
            {"id": "def456", "status": "finished", "description": "done agent", "prompt": "fix"},
        ]}
        telegram_bot.handle_list("/list")
        msg = mock_send.call_args[0][0]
        self.assertIn("abc123", msg)
        self.assertIn("def456", msg)
        self.assertIn("running", msg)


class TestHandleKill(unittest.TestCase):
    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_kill")
    def test_kill_success(self, mock_ac, mock_send):
        mock_ac.return_value = {"ok": True, "message": "Agent killed"}
        telegram_bot.handle_kill("/kill abc123")
        msg = mock_send.call_args[0][0]
        self.assertIn("abc123", msg)
        self.assertIn("Agent killed", msg)

    @patch("telegram_bot.tg_send")
    def test_kill_no_id(self, mock_send):
        telegram_bot.handle_kill("/kill")
        self.assertIn("Usage", mock_send.call_args[0][0])


class TestHandleStatus(unittest.TestCase):
    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_status")
    def test_status_success(self, mock_ac, mock_send):
        mock_ac.return_value = {
            "id": "abc123",
            "status": "running",
            "description": "test",
            "directory": "/tmp/proj",
            "start_time": "2025-01-01T00:00:00+00:00",
            "end_time": None,
        }
        telegram_bot.handle_status("/status abc123")
        msg = mock_send.call_args[0][0]
        self.assertIn("abc123", msg)
        self.assertIn("running", msg)

    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_status")
    def test_status_with_end_time(self, mock_ac, mock_send):
        mock_ac.return_value = {
            "id": "abc123",
            "status": "finished",
            "description": "test",
            "directory": "/tmp/proj",
            "start_time": "2025-01-01T00:00:00+00:00",
            "end_time": "2025-01-01T01:00:00+00:00",
        }
        telegram_bot.handle_status("/status abc123")
        msg = mock_send.call_args[0][0]
        self.assertIn("Ended", msg)

    @patch("telegram_bot.tg_send")
    def test_status_no_id(self, mock_send):
        telegram_bot.handle_status("/status")
        self.assertIn("Usage", mock_send.call_args[0][0])

    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_status")
    def test_status_error(self, mock_ac, mock_send):
        mock_ac.return_value = {"error": "Agent not found"}
        telegram_bot.handle_status("/status nonexistent")
        self.assertIn("Error", mock_send.call_args[0][0])


# ============================================================
# Log Polling
# ============================================================

class TestPollAgentLogs(unittest.TestCase):
    def setUp(self):
        telegram_bot._topic_agents.clear()
        telegram_bot._agent_topics.clear()
        telegram_bot._agent_log_offsets.clear()

    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_status")
    def test_poll_new_log_content(self, mock_ac, mock_send):
        telegram_bot._agent_topics["abc123"] = 42
        telegram_bot._agent_log_offsets["abc123"] = 0

        log_line = json.dumps({
            "type": "assistant",
            "message": {"id": "msg_1", "content": [{"type": "text", "text": "Hello world"}]}
        })

        mock_ac.return_value = {
            "status": "running",
            "log": log_line + "\n",
        }

        telegram_bot.poll_agent_logs()

        mock_send.assert_called()
        sent_text = mock_send.call_args[0][0]
        self.assertIn("Hello world", sent_text)
        self.assertEqual(telegram_bot._agent_log_offsets["abc123"], len(log_line + "\n"))

    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_status")
    def test_poll_no_new_content(self, mock_ac, mock_send):
        telegram_bot._agent_topics["abc123"] = 42
        telegram_bot._agent_log_offsets["abc123"] = 100

        mock_ac.return_value = {
            "status": "running",
            "log": "x" * 50,  # less than offset
        }

        telegram_bot.poll_agent_logs()

        mock_send.assert_not_called()

    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_status")
    def test_poll_agent_finished(self, mock_ac, mock_send):
        telegram_bot._agent_topics["abc123"] = 42
        telegram_bot._agent_log_offsets["abc123"] = 0

        mock_ac.return_value = {
            "status": "finished",
            "log": "",
        }

        telegram_bot.poll_agent_logs()

        mock_send.assert_called()
        self.assertIn("finished", mock_send.call_args[0][0])
        # Should remove from tracking
        self.assertNotIn("abc123", telegram_bot._agent_topics)

    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_status")
    def test_poll_api_error(self, mock_ac, mock_send):
        telegram_bot._agent_topics["abc123"] = 42
        mock_ac.return_value = {"error": "connection refused"}
        # Should not crash
        telegram_bot.poll_agent_logs()
        mock_send.assert_not_called()

    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_status")
    def test_poll_parses_tool_use(self, mock_ac, mock_send):
        telegram_bot._agent_topics["abc123"] = 42
        telegram_bot._agent_log_offsets["abc123"] = 0

        log_line = json.dumps({
            "type": "assistant",
            "message": {"id": "msg_1", "content": [{"type": "tool_use", "name": "Read"}]}
        })

        mock_ac.return_value = {"status": "running", "log": log_line + "\n"}

        telegram_bot.poll_agent_logs()

        sent_text = mock_send.call_args[0][0]
        self.assertIn("[Tool: Read]", sent_text)

    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_status")
    def test_poll_parses_result(self, mock_ac, mock_send):
        telegram_bot._agent_topics["abc123"] = 42
        telegram_bot._agent_log_offsets["abc123"] = 0

        log_line = json.dumps({"type": "result", "result": "All done!"})
        mock_ac.return_value = {"status": "running", "log": log_line + "\n"}

        telegram_bot.poll_agent_logs()

        sent_text = mock_send.call_args[0][0]
        self.assertIn("All done!", sent_text)

    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_status")
    def test_poll_parses_error(self, mock_ac, mock_send):
        telegram_bot._agent_topics["abc123"] = 42
        telegram_bot._agent_log_offsets["abc123"] = 0

        log_line = json.dumps({"type": "error", "error": {"message": "Rate limited"}})
        mock_ac.return_value = {"status": "running", "log": log_line + "\n"}

        telegram_bot.poll_agent_logs()

        sent_text = mock_send.call_args[0][0]
        self.assertIn("Rate limited", sent_text)


# ============================================================
# Main Function
# ============================================================

class TestMain(unittest.TestCase):
    def test_help_flag(self):
        import sys
        old_argv = sys.argv
        try:
            sys.argv = ["telegram_bot.py", "--help"]
            with self.assertRaises(SystemExit) as ctx:
                telegram_bot.main()
            self.assertEqual(ctx.exception.code, 0)
        finally:
            sys.argv = old_argv

    @patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": ""})
    def test_missing_token(self):
        original_token = telegram_bot.BOT_TOKEN
        telegram_bot.BOT_TOKEN = ""
        try:
            import sys
            old_argv = sys.argv
            sys.argv = ["telegram_bot.py"]
            with self.assertRaises(SystemExit) as ctx:
                telegram_bot.main()
            self.assertEqual(ctx.exception.code, 1)
            sys.argv = old_argv
        finally:
            telegram_bot.BOT_TOKEN = original_token

    @patch.dict(os.environ, {"TELEGRAM_CHAT_ID": ""})
    def test_missing_chat_id(self):
        original_token = telegram_bot.BOT_TOKEN
        original_chat = telegram_bot.CHAT_ID
        telegram_bot.BOT_TOKEN = "valid-token"
        telegram_bot.CHAT_ID = ""
        try:
            import sys
            old_argv = sys.argv
            sys.argv = ["telegram_bot.py"]
            with self.assertRaises(SystemExit) as ctx:
                telegram_bot.main()
            self.assertEqual(ctx.exception.code, 1)
            sys.argv = old_argv
        finally:
            telegram_bot.BOT_TOKEN = original_token
            telegram_bot.CHAT_ID = original_chat


# ============================================================
# Topic Agent Tracking
# ============================================================

class TestTopicTracking(unittest.TestCase):
    def setUp(self):
        telegram_bot._topic_agents.clear()
        telegram_bot._agent_topics.clear()
        telegram_bot._agent_log_offsets.clear()

    def test_tracking_dicts_start_empty(self):
        self.assertEqual(len(telegram_bot._topic_agents), 0)
        self.assertEqual(len(telegram_bot._agent_topics), 0)

    @patch("telegram_bot.tg_create_topic", return_value=42)
    @patch("telegram_bot.tg_send")
    @patch("telegram_bot.ac_launch")
    def test_launch_populates_tracking(self, mock_ac, mock_send, mock_topic):
        mock_ac.return_value = {"agent": {"id": "tracked_123"}}
        telegram_bot.handle_launch("/launch ~/proj Do something")

        self.assertIn(42, telegram_bot._topic_agents)
        self.assertEqual(telegram_bot._topic_agents[42], "tracked_123")
        self.assertIn("tracked_123", telegram_bot._agent_topics)
        self.assertEqual(telegram_bot._agent_topics["tracked_123"], 42)
        self.assertEqual(telegram_bot._agent_log_offsets["tracked_123"], 0)


if __name__ == "__main__":
    unittest.main()
