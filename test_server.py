#!/usr/bin/env python3
"""Tests for AgentControl server.py — database, agent management, session memory, and HTTP API."""

import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from http.server import HTTPServer
from io import BytesIO
from unittest.mock import patch, MagicMock
from urllib.parse import urlencode
from urllib.request import Request, urlopen

# We need to patch module-level paths BEFORE importing server
_tmpdir = tempfile.mkdtemp(prefix="agentcontrol_test_")
os.environ.setdefault("HOME", os.path.expanduser("~"))

import server


def setUpModule():
    """Redirect all server paths to temp directory."""
    server.DB_PATH = os.path.join(_tmpdir, "agents.db")
    server.LOG_DIR = os.path.join(_tmpdir, "logs")
    server.SESSION_DIR = os.path.join(_tmpdir, "sessions")
    os.makedirs(server.LOG_DIR, exist_ok=True)
    os.makedirs(server.SESSION_DIR, exist_ok=True)
    server.init_db()


def tearDownModule():
    shutil.rmtree(_tmpdir, ignore_errors=True)


def _fresh_db():
    """Wipe the agents table for a clean test."""
    with server.get_db() as conn:
        conn.execute("DELETE FROM agents")


def _insert_agent(agent_id="test123456ab", status="running", prompt="do stuff",
                  directory="/tmp/proj", description="test agent", log_file=None):
    """Helper to insert a test agent directly."""
    screen_name = f"agent-{agent_id}"
    if log_file is None:
        log_file = os.path.join(server.LOG_DIR, f"{agent_id}.log")
    start_time = "2025-01-01T00:00:00+00:00"
    with server._db_lock:
        with server.get_db() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO agents
                   (id, description, directory, prompt, extra_args, status, screen_name, log_file, start_time)
                   VALUES (?, ?, ?, ?, '', ?, ?, ?, ?)""",
                (agent_id, description, directory, prompt, status, screen_name, log_file, start_time)
            )
    return agent_id


# Sample stream-json log data matching Claude Code output format
SAMPLE_LOG_LINES = [
    json.dumps({"type": "system", "subtype": "init", "session_id": "abc"}),
    json.dumps({
        "type": "assistant",
        "message": {
            "id": "msg_001",
            "content": [
                {"type": "thinking", "thinking": "Let me analyze the code structure and understand what needs to change."},
                {"type": "text", "text": "I'll fix the login bug by updating the auth middleware."},
                {"type": "tool_use", "name": "Read", "input": {"file_path": "/src/auth.py"}},
            ]
        }
    }),
    json.dumps({
        "type": "assistant",
        "message": {
            "id": "msg_002",
            "content": [
                {"type": "text", "text": "I've updated the auth middleware. The fix handles token expiry correctly."},
                {"type": "tool_use", "name": "Edit", "input": {"file_path": "/src/auth.py", "old": "x", "new": "y"}},
            ]
        }
    }),
    json.dumps({
        "type": "result",
        "result": "Fixed the login bug by updating token validation in auth middleware.",
        "cost_usd": 0.05,
        "duration_ms": 12000,
        "num_input_tokens": 5000,
        "num_output_tokens": 1200,
    }),
]

SAMPLE_LOG_WITH_ERROR = [
    json.dumps({"type": "error", "error": {"message": "Rate limit exceeded"}}),
]

SAMPLE_LOG_WITH_USER = [
    json.dumps({"type": "user", "message": {"content": "Now fix the signup flow too"}}),
]


def _write_log(agent_id, lines):
    """Write sample log lines for an agent."""
    log_file = os.path.join(server.LOG_DIR, f"{agent_id}.log")
    with open(log_file, "w") as f:
        f.write("\n".join(lines) + "\n")
    return log_file


# ============================================================
# Database Tests
# ============================================================

class TestDatabase(unittest.TestCase):
    def setUp(self):
        _fresh_db()

    def test_get_db_returns_connection(self):
        conn = server.get_db()
        self.assertIsInstance(conn, sqlite3.Connection)
        # Row factory should be set
        row = conn.execute("SELECT 1 as val").fetchone()
        self.assertEqual(row["val"], 1)
        conn.close()

    def test_init_db_creates_table(self):
        conn = server.get_db()
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='agents'"
        ).fetchall()
        self.assertEqual(len(tables), 1)
        conn.close()

    def test_init_db_creates_index(self):
        conn = server.get_db()
        indexes = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_agents_status'"
        ).fetchall()
        self.assertEqual(len(indexes), 1)
        conn.close()


# ============================================================
# Agent Management Tests
# ============================================================

class TestRegisterAgent(unittest.TestCase):
    def setUp(self):
        _fresh_db()

    def test_register_returns_id(self):
        agent_id = server.register_agent("/tmp/proj", "test", "")
        self.assertEqual(len(agent_id), 12)
        self.assertTrue(agent_id.isalnum())

    def test_register_creates_db_record(self):
        agent_id = server.register_agent("/tmp/proj", "my desc", "--model sonnet")
        agent = server.get_agent(agent_id)
        self.assertIsNotNone(agent)
        self.assertEqual(agent["directory"], "/tmp/proj")
        self.assertEqual(agent["description"], "my desc")
        self.assertEqual(agent["extra_args"], "--model sonnet")
        self.assertEqual(agent["status"], "running")
        self.assertEqual(agent["prompt"], "(interactive)")
        self.assertIn("agent-", agent["screen_name"])

    def test_register_sets_start_time(self):
        agent_id = server.register_agent("/tmp/proj")
        agent = server.get_agent(agent_id)
        self.assertIsNotNone(agent["start_time"])
        # Should be ISO format
        self.assertIn("T", agent["start_time"])

    def test_register_unique_ids(self):
        ids = set()
        for _ in range(20):
            ids.add(server.register_agent("/tmp/proj"))
        self.assertEqual(len(ids), 20)


class TestGetAgent(unittest.TestCase):
    def setUp(self):
        _fresh_db()

    def test_get_existing_agent(self):
        _insert_agent("aabbccddee11")
        agent = server.get_agent("aabbccddee11")
        self.assertIsNotNone(agent)
        self.assertEqual(agent["id"], "aabbccddee11")

    def test_get_nonexistent_agent(self):
        agent = server.get_agent("doesnotexist")
        self.assertIsNone(agent)

    def test_get_returns_dict(self):
        _insert_agent("aabbccddee22")
        agent = server.get_agent("aabbccddee22")
        self.assertIsInstance(agent, dict)


class TestListAgents(unittest.TestCase):
    def setUp(self):
        _fresh_db()

    def test_list_empty(self):
        agents = server.list_agents()
        self.assertEqual(agents, [])

    def test_list_all(self):
        _insert_agent("agent_a", status="running")
        _insert_agent("agent_b", status="finished")
        agents = server.list_agents()
        self.assertEqual(len(agents), 2)

    def test_list_filter_status(self):
        _insert_agent("agent_a", status="running")
        _insert_agent("agent_b", status="finished")
        _insert_agent("agent_c", status="killed")
        running = server.list_agents(status="running")
        self.assertEqual(len(running), 1)
        self.assertEqual(running[0]["id"], "agent_a")

    def test_list_sorted_by_start_time_desc(self):
        _insert_agent("agent_a")
        _insert_agent("agent_b")
        agents = server.list_agents()
        # Both have same start_time, so just check we get both
        self.assertEqual(len(agents), 2)


class TestKillAgent(unittest.TestCase):
    def setUp(self):
        _fresh_db()

    @patch("server.subprocess.run")
    def test_kill_running_agent(self, mock_run):
        _insert_agent("kill_me_1234", status="running")
        ok, msg = server.kill_agent("kill_me_1234")
        self.assertTrue(ok)
        self.assertEqual(msg, "Agent killed")
        # Verify status updated
        agent = server.get_agent("kill_me_1234")
        self.assertEqual(agent["status"], "killed")
        self.assertIsNotNone(agent["end_time"])

    def test_kill_nonexistent(self):
        ok, msg = server.kill_agent("doesnotexist")
        self.assertFalse(ok)
        self.assertIn("not found", msg.lower())

    def test_kill_already_finished(self):
        _insert_agent("finished_one", status="finished")
        ok, msg = server.kill_agent("finished_one")
        self.assertFalse(ok)
        self.assertIn("not running", msg.lower())

    @patch("server.subprocess.run", side_effect=Exception("screen error"))
    def test_kill_screen_error_still_updates_db(self, mock_run):
        _insert_agent("kill_err_123", status="running")
        ok, msg = server.kill_agent("kill_err_123")
        self.assertTrue(ok)
        agent = server.get_agent("kill_err_123")
        self.assertEqual(agent["status"], "killed")


class TestGetAgentLog(unittest.TestCase):
    def setUp(self):
        _fresh_db()

    def test_log_nonexistent_agent(self):
        result = server.get_agent_log("nonexistent")
        self.assertIsNone(result)

    def test_log_no_file(self):
        _insert_agent("nolog12345a", log_file="/nonexistent/path.log")
        result = server.get_agent_log("nolog12345a")
        self.assertEqual(result, "")

    def test_log_with_content(self):
        agent_id = "haslog123456"
        log_file = _write_log(agent_id, ["line1", "line2", "line3"])
        _insert_agent(agent_id, log_file=log_file)
        result = server.get_agent_log(agent_id)
        self.assertIn("line1", result)
        self.assertIn("line3", result)


# ============================================================
# Screen Helpers Tests
# ============================================================

class TestScreenHelpers(unittest.TestCase):
    @patch("server.subprocess.run")
    def test_get_screen_pid_found(self, mock_run):
        mock_run.return_value = MagicMock(
            stdout="There are screens on:\n\t12345.agent-abc123\t(Detached)\n1 Socket in /tmp/screens.\n"
        )
        pid = server._get_screen_pid("agent-abc123")
        self.assertEqual(pid, 12345)

    @patch("server.subprocess.run")
    def test_get_screen_pid_not_found(self, mock_run):
        mock_run.return_value = MagicMock(stdout="No Sockets found.\n")
        pid = server._get_screen_pid("agent-nonexist")
        self.assertIsNone(pid)

    @patch("server.subprocess.run")
    def test_is_screen_alive_true(self, mock_run):
        mock_run.return_value = MagicMock(stdout="12345.agent-abc123\t(Detached)")
        self.assertTrue(server._is_screen_alive("agent-abc123"))

    @patch("server.subprocess.run")
    def test_is_screen_alive_false(self, mock_run):
        mock_run.return_value = MagicMock(stdout="No Sockets found.")
        self.assertFalse(server._is_screen_alive("agent-nonexist"))

    @patch("server.subprocess.run", side_effect=Exception("timeout"))
    def test_is_screen_alive_error(self, mock_run):
        self.assertFalse(server._is_screen_alive("agent-error"))


# ============================================================
# Session Memory Tests
# ============================================================

class TestGetSessionDir(unittest.TestCase):
    def test_creates_directory(self):
        d = server._get_session_dir("newsession123")
        self.assertTrue(os.path.isdir(d))
        self.assertIn("newsession123", d)

    def test_idempotent(self):
        d1 = server._get_session_dir("idem123")
        d2 = server._get_session_dir("idem123")
        self.assertEqual(d1, d2)


class TestParseSessionLog(unittest.TestCase):
    def setUp(self):
        _fresh_db()

    def test_parse_full_log(self):
        agent_id = "parse_full_12"
        log_file = _write_log(agent_id, SAMPLE_LOG_LINES)
        _insert_agent(agent_id, log_file=log_file)

        server.parse_session_log(agent_id)

        session_dir = server._get_session_dir(agent_id)

        # Check transcript.jsonl was created
        transcript_path = os.path.join(session_dir, "transcript.jsonl")
        self.assertTrue(os.path.exists(transcript_path))
        with open(transcript_path) as f:
            entries = [json.loads(line) for line in f if line.strip()]
        # Should have 2 assistant entries + 1 result = 3
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[0]["role"], "assistant")
        self.assertEqual(entries[1]["role"], "assistant")
        self.assertEqual(entries[2]["role"], "result")

    def test_parse_extracts_thinking(self):
        agent_id = "parse_think1"
        log_file = _write_log(agent_id, SAMPLE_LOG_LINES)
        _insert_agent(agent_id, log_file=log_file)

        server.parse_session_log(agent_id)

        session_dir = server._get_session_dir(agent_id)
        thinking_path = os.path.join(session_dir, "thinking.jsonl")
        self.assertTrue(os.path.exists(thinking_path))
        with open(thinking_path) as f:
            entries = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(entries), 1)
        self.assertIn("analyze the code", entries[0]["thinking"])
        self.assertEqual(entries[0]["agent_id"], agent_id)

    def test_parse_creates_raw_log(self):
        agent_id = "parse_raw_12"
        log_file = _write_log(agent_id, SAMPLE_LOG_LINES)
        _insert_agent(agent_id, log_file=log_file)

        server.parse_session_log(agent_id)

        session_dir = server._get_session_dir(agent_id)
        raw_path = os.path.join(session_dir, "raw.log")
        self.assertTrue(os.path.exists(raw_path))
        with open(raw_path) as f:
            content = f.read()
        self.assertIn('"type": "assistant"', content)

    def test_parse_handles_errors(self):
        agent_id = "parse_err_12"
        log_file = _write_log(agent_id, SAMPLE_LOG_WITH_ERROR)
        _insert_agent(agent_id, log_file=log_file)

        server.parse_session_log(agent_id)

        session_dir = server._get_session_dir(agent_id)
        transcript_path = os.path.join(session_dir, "transcript.jsonl")
        with open(transcript_path) as f:
            entries = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["role"], "error")
        self.assertIn("Rate limit", entries[0]["error"])

    def test_parse_handles_user_messages(self):
        agent_id = "parse_usr_12"
        log_file = _write_log(agent_id, SAMPLE_LOG_WITH_USER)
        _insert_agent(agent_id, log_file=log_file)

        server.parse_session_log(agent_id)

        session_dir = server._get_session_dir(agent_id)
        transcript_path = os.path.join(session_dir, "transcript.jsonl")
        with open(transcript_path) as f:
            entries = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["role"], "user")

    def test_parse_nonexistent_agent(self):
        # Should not raise
        server.parse_session_log("doesnotexist")

    def test_parse_no_log_file(self):
        _insert_agent("nologfile_12", log_file="/nonexistent.log")
        # Should not raise
        server.parse_session_log("nologfile_12")

    def test_parse_malformed_json_lines(self):
        agent_id = "parse_bad_12"
        log_file = _write_log(agent_id, [
            "this is not json",
            json.dumps({"type": "result", "result": "ok"}),
            "{malformed",
        ])
        _insert_agent(agent_id, log_file=log_file)

        server.parse_session_log(agent_id)

        session_dir = server._get_session_dir(agent_id)
        transcript_path = os.path.join(session_dir, "transcript.jsonl")
        with open(transcript_path) as f:
            entries = [json.loads(line) for line in f if line.strip()]
        # Only the valid result line should be captured
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["role"], "result")

    def test_parse_empty_log(self):
        agent_id = "parse_empty1"
        log_file = _write_log(agent_id, ["", "  ", ""])
        _insert_agent(agent_id, log_file=log_file)

        server.parse_session_log(agent_id)

        session_dir = server._get_session_dir(agent_id)
        transcript_path = os.path.join(session_dir, "transcript.jsonl")
        with open(transcript_path) as f:
            entries = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(entries), 0)

    def test_no_thinking_file_when_no_thinking_blocks(self):
        agent_id = "no_think_12"
        # Log with only a result, no thinking blocks
        log_file = _write_log(agent_id, [
            json.dumps({"type": "result", "result": "done"})
        ])
        _insert_agent(agent_id, log_file=log_file)

        server.parse_session_log(agent_id)

        session_dir = server._get_session_dir(agent_id)
        thinking_path = os.path.join(session_dir, "thinking.jsonl")
        self.assertFalse(os.path.exists(thinking_path))

    def test_parse_tool_use_content(self):
        agent_id = "parse_tool_1"
        log_file = _write_log(agent_id, SAMPLE_LOG_LINES)
        _insert_agent(agent_id, log_file=log_file)

        server.parse_session_log(agent_id)

        session_dir = server._get_session_dir(agent_id)
        transcript_path = os.path.join(session_dir, "transcript.jsonl")
        with open(transcript_path) as f:
            entries = [json.loads(line) for line in f if line.strip()]

        # First assistant message has thinking + text + tool_use
        content = entries[0]["content"]
        types = [c["type"] for c in content]
        self.assertIn("thinking", types)
        self.assertIn("text", types)
        self.assertIn("tool_use", types)

        # Check tool_use has name
        tool = next(c for c in content if c["type"] == "tool_use")
        self.assertEqual(tool["name"], "Read")

    def test_parse_result_metadata(self):
        agent_id = "parse_meta_1"
        log_file = _write_log(agent_id, SAMPLE_LOG_LINES)
        _insert_agent(agent_id, log_file=log_file)

        server.parse_session_log(agent_id)

        session_dir = server._get_session_dir(agent_id)
        transcript_path = os.path.join(session_dir, "transcript.jsonl")
        with open(transcript_path) as f:
            entries = [json.loads(line) for line in f if line.strip()]

        result_entry = entries[-1]
        self.assertEqual(result_entry["role"], "result")
        self.assertEqual(result_entry["cost"], 0.05)
        self.assertEqual(result_entry["duration"], 12000)
        self.assertEqual(result_entry["tokens_in"], 5000)
        self.assertEqual(result_entry["tokens_out"], 1200)


# ============================================================
# Context Generation Tests
# ============================================================

class TestGenerateContextMd(unittest.TestCase):
    def setUp(self):
        _fresh_db()

    def test_generate_basic_context(self):
        agent_id = "ctx_basic_12"
        log_file = _write_log(agent_id, SAMPLE_LOG_LINES)
        _insert_agent(agent_id, log_file=log_file, description="Fix login bug",
                      directory="/home/user/webapp")

        server.parse_session_log(agent_id)
        context = server.generate_context_md(agent_id)

        self.assertIsNotNone(context)
        self.assertIn("# Session Context", context)
        self.assertIn(agent_id, context)
        self.assertIn("Fix login bug", context)
        self.assertIn("/home/user/webapp", context)

    def test_context_includes_tools(self):
        agent_id = "ctx_tools_12"
        log_file = _write_log(agent_id, SAMPLE_LOG_LINES)
        _insert_agent(agent_id, log_file=log_file)

        server.parse_session_log(agent_id)
        context = server.generate_context_md(agent_id)

        self.assertIn("## Tools Used", context)
        self.assertIn("Read", context)
        self.assertIn("Edit", context)

    def test_context_includes_result(self):
        agent_id = "ctx_result_1"
        log_file = _write_log(agent_id, SAMPLE_LOG_LINES)
        _insert_agent(agent_id, log_file=log_file)

        server.parse_session_log(agent_id)
        context = server.generate_context_md(agent_id)

        self.assertIn("## Result", context)
        self.assertIn("Fixed the login bug", context)

    def test_context_includes_conversation(self):
        agent_id = "ctx_conv_123"
        log_file = _write_log(agent_id, SAMPLE_LOG_LINES)
        _insert_agent(agent_id, log_file=log_file)

        server.parse_session_log(agent_id)
        context = server.generate_context_md(agent_id)

        self.assertIn("## Conversation Summary", context)
        self.assertIn("auth middleware", context)

    def test_context_writes_file(self):
        agent_id = "ctx_file_123"
        log_file = _write_log(agent_id, SAMPLE_LOG_LINES)
        _insert_agent(agent_id, log_file=log_file)

        server.parse_session_log(agent_id)
        server.generate_context_md(agent_id)

        context_path = os.path.join(server.SESSION_DIR, agent_id, "context.md")
        self.assertTrue(os.path.exists(context_path))
        with open(context_path) as f:
            content = f.read()
        self.assertIn("# Session Context", content)

    def test_context_nonexistent_agent(self):
        result = server.generate_context_md("nonexistent99")
        self.assertIsNone(result)

    def test_context_no_transcript(self):
        agent_id = "ctx_notrans1"
        _insert_agent(agent_id, log_file="/nonexistent.log")
        context = server.generate_context_md(agent_id)
        self.assertIsNotNone(context)
        self.assertIn("# Session Context", context)
        self.assertIn(agent_id, context)

    def test_context_includes_prompt(self):
        agent_id = "ctx_prompt_1"
        log_file = _write_log(agent_id, SAMPLE_LOG_LINES)
        _insert_agent(agent_id, log_file=log_file, prompt="Fix the login bug in auth.py")

        server.parse_session_log(agent_id)
        context = server.generate_context_md(agent_id)

        self.assertIn("Original prompt", context)
        self.assertIn("Fix the login bug", context)

    def test_context_omits_interactive_prompt(self):
        agent_id = "ctx_inter_12"
        _insert_agent(agent_id, prompt="(interactive)")
        context = server.generate_context_md(agent_id)
        self.assertNotIn("Original prompt", context)

    def test_context_includes_errors(self):
        agent_id = "ctx_errors_1"
        log_file = _write_log(agent_id, SAMPLE_LOG_WITH_ERROR)
        _insert_agent(agent_id, log_file=log_file)

        server.parse_session_log(agent_id)
        context = server.generate_context_md(agent_id)

        self.assertIn("## Errors", context)
        self.assertIn("Rate limit", context)

    def test_context_many_messages_truncated(self):
        """When there are more than 3 text blocks, only first and last are shown."""
        agent_id = "ctx_trunc_12"
        lines = []
        for i in range(5):
            lines.append(json.dumps({
                "type": "assistant",
                "message": {
                    "id": f"msg_{i}",
                    "content": [{"type": "text", "text": f"Message number {i}"}]
                }
            }))
        log_file = _write_log(agent_id, lines)
        _insert_agent(agent_id, log_file=log_file)

        server.parse_session_log(agent_id)
        context = server.generate_context_md(agent_id)

        self.assertIn("Message number 0", context)
        self.assertIn("Message number 4", context)
        self.assertIn("more assistant messages", context)


# ============================================================
# HTTP API Tests
# ============================================================

class TestHTTPAPI(unittest.TestCase):
    """Test HTTP endpoints using a real HTTP server on a random port."""

    @classmethod
    def setUpClass(cls):
        _fresh_db()

        class ReusableHTTPServer(HTTPServer):
            allow_reuse_address = True

        cls.server = ReusableHTTPServer(("127.0.0.1", 0), server.AgentHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        _fresh_db()

    def _get(self, path):
        req = Request(f"{self.base_url}{path}")
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode())
        except Exception as e:
            if hasattr(e, 'read'):
                return e.code, json.loads(e.read().decode())
            raise

    def _post(self, path, data=None):
        body = json.dumps(data or {}).encode()
        req = Request(f"{self.base_url}{path}", data=body,
                      headers={"Content-Type": "application/json"})
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode())
        except Exception as e:
            # urllib raises on 4xx/5xx
            if hasattr(e, 'read'):
                return e.code, json.loads(e.read().decode())
            raise

    # --- GET / ---

    def test_dashboard(self):
        req = Request(f"{self.base_url}/")
        with urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode()
            self.assertIn("AgentControl", html)
            self.assertIn("<!DOCTYPE html>", html)

    # --- GET /api/agents ---

    def test_list_agents_empty(self):
        status, data = self._get("/api/agents")
        self.assertEqual(status, 200)
        self.assertEqual(data["agents"], [])

    def test_list_agents_with_data(self):
        _insert_agent("api_list_1ab", description="agent one")
        _insert_agent("api_list_2cd", description="agent two")
        status, data = self._get("/api/agents")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["agents"]), 2)

    def test_list_agents_filter_status(self):
        _insert_agent("api_filt_1ab", status="running")
        _insert_agent("api_filt_2cd", status="finished")
        status, data = self._get("/api/agents?status=running")
        self.assertEqual(len(data["agents"]), 1)
        self.assertEqual(data["agents"][0]["id"], "api_filt_1ab")

    # --- GET /api/agents/<id> ---

    def test_get_agent(self):
        _insert_agent("api_get_12ab")
        status, data = self._get("/api/agents/api_get_12ab")
        self.assertEqual(status, 200)
        self.assertEqual(data["id"], "api_get_12ab")
        self.assertIn("log", data)

    def test_get_agent_not_found(self):
        status, data = self._get("/api/agents/nonexistent1")
        self.assertEqual(status, 404)
        self.assertIn("error", data)

    # --- POST /api/agents (interactive) ---

    def test_register_interactive(self):
        status, data = self._post("/api/agents", {
            "directory": "/tmp/proj",
            "description": "test session",
            "mode": "interactive",
        })
        self.assertEqual(status, 201)
        self.assertIn("agent", data)
        self.assertEqual(data["agent"]["status"], "running")

    def test_register_requires_directory(self):
        status, data = self._post("/api/agents", {
            "mode": "interactive",
            "description": "test",
        })
        self.assertEqual(status, 400)
        self.assertIn("directory", data["error"].lower())

    # --- POST /api/agents/<id>/kill ---

    @patch("server.subprocess.run")
    def test_kill_via_api(self, mock_run):
        _insert_agent("api_kill_1ab", status="running")
        status, data = self._post("/api/agents/api_kill_1ab/kill")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])

    def test_kill_nonexistent_via_api(self):
        status, data = self._post("/api/agents/nonexistent1/kill")
        self.assertEqual(status, 400)
        self.assertFalse(data["ok"])

    # --- POST /api/agents/<id>/send ---

    @patch("server.subprocess.run")
    def test_send_message(self, mock_run):
        _insert_agent("api_send_1ab", status="running")
        mock_run.return_value = MagicMock()
        status, data = self._post("/api/agents/api_send_1ab/send", {"message": "hello"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])

    def test_send_empty_message(self):
        _insert_agent("api_send_2cd", status="running")
        status, data = self._post("/api/agents/api_send_2cd/send", {"message": ""})
        self.assertEqual(status, 400)
        self.assertIn("error", data)

    # --- GET /api/agents/<id>/thinking ---

    def test_thinking_endpoint_no_data(self):
        _insert_agent("api_think_1a")
        status, data = self._get("/api/agents/api_think_1a/thinking")
        self.assertEqual(status, 200)
        self.assertEqual(data["thinking"], [])

    def test_thinking_endpoint_with_data(self):
        agent_id = "api_think_2b"
        log_file = _write_log(agent_id, SAMPLE_LOG_LINES)
        _insert_agent(agent_id, log_file=log_file)
        server.parse_session_log(agent_id)

        status, data = self._get(f"/api/agents/{agent_id}/thinking")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["thinking"]), 1)
        self.assertIn("analyze the code", data["thinking"][0]["thinking"])

    # --- GET /api/agents/<id>/context ---

    def test_context_endpoint(self):
        agent_id = "api_ctx_12ab"
        log_file = _write_log(agent_id, SAMPLE_LOG_LINES)
        _insert_agent(agent_id, log_file=log_file)
        server.parse_session_log(agent_id)
        server.generate_context_md(agent_id)

        status, data = self._get(f"/api/agents/{agent_id}/context")
        self.assertEqual(status, 200)
        self.assertIn("Session Context", data["context"])

    def test_context_endpoint_auto_generates(self):
        agent_id = "api_ctx_auto"
        log_file = _write_log(agent_id, SAMPLE_LOG_LINES)
        _insert_agent(agent_id, log_file=log_file)
        # Don't pre-generate — endpoint should do it

        status, data = self._get(f"/api/agents/{agent_id}/context")
        self.assertEqual(status, 200)
        self.assertIn("Session Context", data["context"])

    # --- GET /api/agents/<id>/transcript ---

    def test_transcript_endpoint(self):
        agent_id = "api_trans_12"
        log_file = _write_log(agent_id, SAMPLE_LOG_LINES)
        _insert_agent(agent_id, log_file=log_file)
        server.parse_session_log(agent_id)

        status, data = self._get(f"/api/agents/{agent_id}/transcript")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["transcript"]), 3)

    def test_transcript_endpoint_auto_parses(self):
        agent_id = "api_trans_au"
        log_file = _write_log(agent_id, SAMPLE_LOG_LINES)
        _insert_agent(agent_id, log_file=log_file)

        status, data = self._get(f"/api/agents/{agent_id}/transcript")
        self.assertEqual(status, 200)
        self.assertGreater(len(data["transcript"]), 0)

    # --- 404 ---

    def test_unknown_endpoint(self):
        status, data = self._get("/api/unknown")
        self.assertEqual(status, 404)


# ============================================================
# Launch Agent Tests (mocked screen)
# ============================================================

class TestLaunchAgent(unittest.TestCase):
    def setUp(self):
        _fresh_db()

    @patch("server.subprocess.run")
    @patch("server._get_screen_pid", return_value=99999)
    def test_launch_creates_agent(self, mock_pid, mock_run):
        agent_id = server.launch_agent("/tmp/proj", "fix the bug", "bug fix")
        self.assertIsNotNone(agent_id)
        agent = server.get_agent(agent_id)
        self.assertEqual(agent["status"], "running")
        self.assertEqual(agent["prompt"], "fix the bug")
        self.assertEqual(agent["description"], "bug fix")
        self.assertEqual(agent["pid"], 99999)

    @patch("server.subprocess.run")
    @patch("server._get_screen_pid", return_value=99999)
    def test_launch_creates_session_dir(self, mock_pid, mock_run):
        agent_id = server.launch_agent("/tmp/proj", "test prompt")
        session_dir = os.path.join(server.SESSION_DIR, agent_id)
        self.assertTrue(os.path.isdir(session_dir))

    @patch("server.subprocess.run")
    @patch("server._get_screen_pid", return_value=99999)
    def test_launch_screen_command_has_scrollback(self, mock_pid, mock_run):
        server.launch_agent("/tmp/proj", "test prompt")
        call_args = mock_run.call_args_list[0]
        cmd = call_args[0][0]
        self.assertIn("-h", cmd)
        self.assertIn("50000", cmd)

    @patch("server.subprocess.run")
    @patch("server._get_screen_pid", return_value=99999)
    def test_launch_screen_command_has_logging(self, mock_pid, mock_run):
        server.launch_agent("/tmp/proj", "test prompt")
        call_args = mock_run.call_args_list[0]
        cmd = call_args[0][0]
        self.assertIn("-L", cmd)
        self.assertIn("-Logfile", cmd)

    @patch("server.subprocess.run", side_effect=Exception("screen not found"))
    def test_launch_screen_failure(self, mock_run):
        with self.assertRaises(Exception):
            server.launch_agent("/tmp/proj", "test prompt")


if __name__ == "__main__":
    unittest.main()
