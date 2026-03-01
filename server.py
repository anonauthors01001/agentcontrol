#!/usr/bin/env python3
"""
AgentControl - Web server for launching, monitoring, and controlling Claude Code CLI agents.
Uses only Python stdlib. Agents run in screen sessions and survive SSH disconnects.
"""

import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
PORT = 8888
DB_PATH = os.path.expanduser("~/.agentcontrol/agents.db")
LOG_DIR = os.path.expanduser("~/.agentcontrol/logs")
SESSION_DIR = os.path.expanduser("~/.agentcontrol/sessions")
POLL_INTERVAL = 3  # seconds between status polls

os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)
os.makedirs(SESSION_DIR, exist_ok=True)

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
_db_lock = threading.Lock()


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS agents (
                id TEXT PRIMARY KEY,
                description TEXT NOT NULL,
                directory TEXT NOT NULL,
                prompt TEXT NOT NULL,
                extra_args TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'running',
                pid INTEGER,
                screen_name TEXT,
                log_file TEXT,
                start_time TEXT NOT NULL,
                end_time TEXT,
                exit_info TEXT
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_agents_status ON agents(status)
        """)


# ---------------------------------------------------------------------------
# Agent Management
# ---------------------------------------------------------------------------

def register_agent(directory, description="", extra_args=""):
    """Register an interactive agent. Screen session is created by the client."""
    agent_id = uuid.uuid4().hex[:12]
    screen_name = f"agent-{agent_id}"
    log_file = os.path.join(LOG_DIR, f"{agent_id}.log")
    start_time = datetime.now(timezone.utc).isoformat()

    with _db_lock:
        with get_db() as conn:
            conn.execute(
                """INSERT INTO agents (id, description, directory, prompt, extra_args,
                   status, screen_name, log_file, start_time)
                   VALUES (?, ?, ?, ?, ?, 'running', ?, ?, ?)""",
                (agent_id, description, directory, "(interactive)", extra_args,
                 screen_name, log_file, start_time)
            )

    return agent_id


def launch_agent(directory, prompt, description="", extra_args=""):
    """Launch a headless agent in a detached screen session."""
    agent_id = uuid.uuid4().hex[:12]
    screen_name = f"agent-{agent_id}"
    log_file = os.path.join(LOG_DIR, f"{agent_id}.log")
    start_time = datetime.now(timezone.utc).isoformat()

    # Build the claude command
    claude_cmd = (
        f'claude --output-format stream-json --verbose '
        f'-p {extra_args} '
        f'{json.dumps(prompt)}'
    )

    # Unset CLAUDECODE to avoid nested session detection
    shell_cmd = f'unset CLAUDECODE && cd {json.dumps(directory)} && {claude_cmd} > {json.dumps(log_file)} 2>&1'

    # Set up screen logging to session directory
    session_dir = _get_session_dir(agent_id)
    screen_log = os.path.join(session_dir, "screen.log")

    screen_cmd = [
        "screen", "-dmS", screen_name,
        "-h", "50000",                    # large scrollback buffer
        "-L", "-Logfile", screen_log,     # enable screen logging
        "bash", "-c", shell_cmd
    ]

    try:
        subprocess.run(screen_cmd, check=True, capture_output=True, timeout=10)
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"Failed to launch screen session: {e.stderr.decode()}")

    time.sleep(0.5)
    pid = _get_screen_pid(screen_name)

    with _db_lock:
        with get_db() as conn:
            conn.execute(
                """INSERT INTO agents (id, description, directory, prompt, extra_args,
                   status, pid, screen_name, log_file, start_time)
                   VALUES (?, ?, ?, ?, ?, 'running', ?, ?, ?, ?)""",
                (agent_id, description, directory, prompt, extra_args,
                 pid, screen_name, log_file, start_time)
            )

    return agent_id


def kill_agent(agent_id):
    with _db_lock:
        with get_db() as conn:
            row = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
            if not row:
                return False, "Agent not found"
            if row["status"] != "running":
                return False, f"Agent is not running (status: {row['status']})"

            screen_name = row["screen_name"]

    # Send quit to screen session
    try:
        subprocess.run(
            ["screen", "-S", screen_name, "-X", "quit"],
            capture_output=True, timeout=5
        )
    except Exception:
        pass

    end_time = datetime.now(timezone.utc).isoformat()
    with _db_lock:
        with get_db() as conn:
            conn.execute(
                "UPDATE agents SET status = 'killed', end_time = ? WHERE id = ?",
                (end_time, agent_id)
            )

    return True, "Agent killed"


def send_to_agent(agent_id, message):
    """Send a follow-up message to a running agent via its stdin through screen."""
    with _db_lock:
        with get_db() as conn:
            row = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
            if not row:
                return False, "Agent not found"
            if row["status"] != "running":
                return False, f"Agent is not running (status: {row['status']})"
            screen_name = row["screen_name"]

    # Send the message as a JSON line to stdin via screen stuff command
    json_msg = json.dumps({"type": "user_message", "content": message})
    try:
        subprocess.run(
            ["screen", "-S", screen_name, "-X", "stuff", json_msg + "\n"],
            capture_output=True, timeout=5, check=True
        )
        return True, "Message sent"
    except subprocess.CalledProcessError as e:
        return False, f"Failed to send: {e.stderr.decode()}"


def get_agent(agent_id):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
        return dict(row) if row else None


def list_agents(status=None, since_hours=None):
    query = "SELECT * FROM agents WHERE 1=1"
    params = []

    if status:
        query += " AND status = ?"
        params.append(status)

    if since_hours:
        cutoff = datetime.now(timezone.utc).timestamp() - (float(since_hours) * 3600)
        cutoff_iso = datetime.fromtimestamp(cutoff, tz=timezone.utc).isoformat()
        query += " AND start_time >= ?"
        params.append(cutoff_iso)

    query += " ORDER BY start_time DESC"

    with get_db() as conn:
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]


def get_agent_log(agent_id, tail_lines=200):
    agent = get_agent(agent_id)
    if not agent:
        return None
    log_file = agent.get("log_file", "")
    if not log_file or not os.path.exists(log_file):
        return ""
    try:
        result = subprocess.run(
            ["tail", "-n", str(tail_lines), log_file],
            capture_output=True, text=True, timeout=5
        )
        return result.stdout
    except Exception:
        return ""


def _get_screen_pid(screen_name):
    """Get the PID of a screen session by name."""
    try:
        result = subprocess.run(
            ["screen", "-ls"],
            capture_output=True, text=True, timeout=5
        )
        for line in result.stdout.splitlines():
            if screen_name in line:
                # Format: "	12345.agent-abc123	(Detached)"
                match = re.search(r'(\d+)\.' + re.escape(screen_name), line)
                if match:
                    return int(match.group(1))
    except Exception:
        pass
    return None


def _is_screen_alive(screen_name):
    """Check if a screen session is still alive."""
    try:
        result = subprocess.run(
            ["screen", "-ls"],
            capture_output=True, text=True, timeout=5
        )
        return screen_name in result.stdout
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Session Memory & Thinking Capture
# ---------------------------------------------------------------------------

def _get_session_dir(agent_id):
    """Get or create the session directory for an agent."""
    d = os.path.join(SESSION_DIR, agent_id)
    os.makedirs(d, exist_ok=True)
    return d


def parse_session_log(agent_id):
    """Parse a headless agent's stream-json log into transcript.jsonl and thinking.jsonl."""
    agent = get_agent(agent_id)
    if not agent:
        return
    log_file = agent.get("log_file", "")
    if not log_file or not os.path.exists(log_file):
        return

    session_dir = _get_session_dir(agent_id)
    transcript_path = os.path.join(session_dir, "transcript.jsonl")
    thinking_path = os.path.join(session_dir, "thinking.jsonl")

    # Copy raw log
    raw_path = os.path.join(session_dir, "raw.log")
    try:
        with open(log_file, "r") as src, open(raw_path, "w") as dst:
            dst.write(src.read())
    except Exception:
        pass

    transcript_entries = []
    thinking_entries = []

    try:
        with open(log_file, "r") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue

                msg_type = obj.get("type", "")

                if msg_type == "assistant" and obj.get("message", {}).get("content"):
                    entry = {
                        "role": "assistant",
                        "content": [],
                        "timestamp": obj.get("message", {}).get("id", ""),
                    }
                    for block in obj["message"]["content"]:
                        btype = block.get("type", "")
                        if btype == "thinking":
                            thinking_entries.append({
                                "agent_id": agent_id,
                                "thinking": block.get("thinking", ""),
                                "timestamp": obj.get("message", {}).get("id", ""),
                            })
                            entry["content"].append({"type": "thinking", "summary": block.get("thinking", "")[:200]})
                        elif btype == "text":
                            entry["content"].append({"type": "text", "text": block.get("text", "")})
                        elif btype == "tool_use":
                            entry["content"].append({
                                "type": "tool_use",
                                "name": block.get("name", ""),
                                "input_preview": str(block.get("input", ""))[:200],
                            })
                    transcript_entries.append(entry)

                elif msg_type == "result":
                    transcript_entries.append({
                        "role": "result",
                        "result": obj.get("result", ""),
                        "cost": obj.get("cost_usd"),
                        "duration": obj.get("duration_ms"),
                        "tokens_in": obj.get("num_input_tokens"),
                        "tokens_out": obj.get("num_output_tokens"),
                    })

                elif msg_type == "user":
                    transcript_entries.append({
                        "role": "user",
                        "content": obj.get("message", {}).get("content", ""),
                    })

                elif msg_type == "error":
                    transcript_entries.append({
                        "role": "error",
                        "error": obj.get("error", {}).get("message", str(obj.get("error", ""))),
                    })

    except Exception as e:
        print(f"[session] Error parsing log for {agent_id}: {e}", file=sys.stderr)
        return

    # Write transcript
    try:
        with open(transcript_path, "w") as f:
            for entry in transcript_entries:
                f.write(json.dumps(entry) + "\n")
    except Exception as e:
        print(f"[session] Error writing transcript for {agent_id}: {e}", file=sys.stderr)

    # Write thinking
    if thinking_entries:
        try:
            with open(thinking_path, "w") as f:
                for entry in thinking_entries:
                    f.write(json.dumps(entry) + "\n")
        except Exception as e:
            print(f"[session] Error writing thinking for {agent_id}: {e}", file=sys.stderr)


def generate_context_md(agent_id):
    """Generate a portable context.md summary for an agent session."""
    agent = get_agent(agent_id)
    if not agent:
        return None

    session_dir = _get_session_dir(agent_id)
    transcript_path = os.path.join(session_dir, "transcript.jsonl")

    # Read transcript entries
    entries = []
    if os.path.exists(transcript_path):
        try:
            with open(transcript_path, "r") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            entries.append(json.loads(line))
                        except json.JSONDecodeError:
                            pass
        except Exception:
            pass

    # Build context.md
    lines = ["# Session Context\n"]
    lines.append("## Metadata\n")
    lines.append(f"- **Agent ID:** {agent_id}")
    lines.append(f"- **Directory:** {agent.get('directory', '')}")
    lines.append(f"- **Description:** {agent.get('description', '')}")
    lines.append(f"- **Status:** {agent.get('status', '')}")
    lines.append(f"- **Started:** {agent.get('start_time', '')}")
    if agent.get("end_time"):
        lines.append(f"- **Ended:** {agent['end_time']}")
    if agent.get("prompt") and agent["prompt"] != "(interactive)":
        lines.append(f"- **Original prompt:** {agent['prompt']}")
    lines.append("")

    # Extract key info from transcript
    tool_uses = []
    text_blocks = []
    result_text = None
    errors = []

    for entry in entries:
        role = entry.get("role", "")
        if role == "assistant":
            for block in entry.get("content", []):
                if block.get("type") == "text":
                    text_blocks.append(block.get("text", ""))
                elif block.get("type") == "tool_use":
                    tool_uses.append(block.get("name", ""))
        elif role == "result":
            result_text = entry.get("result", "")
        elif role == "error":
            errors.append(entry.get("error", ""))

    if text_blocks:
        lines.append("## Conversation Summary\n")
        # Include first and last assistant messages for brevity
        if len(text_blocks) <= 3:
            for t in text_blocks:
                lines.append(t[:500])
                lines.append("")
        else:
            lines.append("### Initial response")
            lines.append(text_blocks[0][:500])
            lines.append("")
            lines.append(f"*... {len(text_blocks) - 2} more assistant messages ...*")
            lines.append("")
            lines.append("### Final response")
            lines.append(text_blocks[-1][:500])
            lines.append("")

    if tool_uses:
        lines.append("## Tools Used\n")
        from collections import Counter
        counts = Counter(tool_uses)
        for name, count in counts.most_common():
            lines.append(f"- {name}: {count}x")
        lines.append("")

    if result_text:
        lines.append("## Result\n")
        lines.append(result_text[:1000])
        lines.append("")

    if errors:
        lines.append("## Errors\n")
        for err in errors:
            lines.append(f"- {err[:200]}")
        lines.append("")

    context_md = "\n".join(lines)

    # Write context.md
    context_path = os.path.join(session_dir, "context.md")
    try:
        with open(context_path, "w") as f:
            f.write(context_md)
    except Exception as e:
        print(f"[session] Error writing context.md for {agent_id}: {e}", file=sys.stderr)

    return context_md


# ---------------------------------------------------------------------------
# Background Poller
# ---------------------------------------------------------------------------

def poll_agent_status():
    """Background thread that checks if running agents are still alive."""
    while True:
        try:
            with get_db() as conn:
                running = conn.execute(
                    "SELECT id, screen_name FROM agents WHERE status = 'running'"
                ).fetchall()

            for row in running:
                agent_id = row["id"]
                screen_name = row["screen_name"]
                if not _is_screen_alive(screen_name):
                    end_time = datetime.now(timezone.utc).isoformat()
                    with _db_lock:
                        with get_db() as conn:
                            conn.execute(
                                "UPDATE agents SET status = 'finished', end_time = ? WHERE id = ? AND status = 'running'",
                                (end_time, agent_id)
                            )
                    # Parse session log and generate context on finish
                    try:
                        parse_session_log(agent_id)
                        generate_context_md(agent_id)
                        print(f"[poller] Session data saved for {agent_id}")
                    except Exception as e:
                        print(f"[poller] Error saving session data for {agent_id}: {e}", file=sys.stderr)
        except Exception as e:
            print(f"[poller] Error: {e}", file=sys.stderr)

        time.sleep(POLL_INTERVAL)


# ---------------------------------------------------------------------------
# HTTP Handler
# ---------------------------------------------------------------------------

class AgentHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Quieter logging
        print(f"[{self.log_date_time_string()}] {format % args}")

    def _send_json(self, data, status=200):
        body = json.dumps(data, indent=2).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", len(body))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html, status=200):
        body = html.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", len(body))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        params = parse_qs(parsed.query)

        if path == "/":
            self._send_html(DASHBOARD_HTML)

        elif path == "/api/agents":
            status = params.get("status", [None])[0]
            since = params.get("since", [None])[0]
            agents = list_agents(status=status, since_hours=since)
            self._send_json({"agents": agents})

        elif path.startswith("/api/agents/") and path.endswith("/thinking"):
            agent_id = path.split("/")[-2]
            thinking_path = os.path.join(SESSION_DIR, agent_id, "thinking.jsonl")
            if not os.path.exists(thinking_path):
                self._send_json({"agent_id": agent_id, "thinking": []})
                return
            entries = []
            with open(thinking_path, "r") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            entries.append(json.loads(line))
                        except json.JSONDecodeError:
                            pass
            self._send_json({"agent_id": agent_id, "thinking": entries})

        elif path.startswith("/api/agents/") and path.endswith("/context"):
            agent_id = path.split("/")[-2]
            context_path = os.path.join(SESSION_DIR, agent_id, "context.md")
            # Generate on demand if not exists
            if not os.path.exists(context_path):
                parse_session_log(agent_id)
                generate_context_md(agent_id)
            if os.path.exists(context_path):
                with open(context_path, "r") as f:
                    self._send_json({"agent_id": agent_id, "context": f.read()})
            else:
                self._send_json({"agent_id": agent_id, "context": ""})

        elif path.startswith("/api/agents/") and path.endswith("/transcript"):
            agent_id = path.split("/")[-2]
            transcript_path = os.path.join(SESSION_DIR, agent_id, "transcript.jsonl")
            if not os.path.exists(transcript_path):
                # Try to parse from raw log
                parse_session_log(agent_id)
            entries = []
            if os.path.exists(transcript_path):
                with open(transcript_path, "r") as f:
                    for line in f:
                        line = line.strip()
                        if line:
                            try:
                                entries.append(json.loads(line))
                            except json.JSONDecodeError:
                                pass
            self._send_json({"agent_id": agent_id, "transcript": entries})

        elif path.startswith("/api/agents/"):
            agent_id = path.split("/")[-1]
            agent = get_agent(agent_id)
            if not agent:
                self._send_json({"error": "Agent not found"}, 404)
                return
            log = get_agent_log(agent_id)
            agent["log"] = log
            self._send_json(agent)

        else:
            self._send_json({"error": "Not found"}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")

        if path == "/api/agents":
            try:
                body = self._read_body()
                mode = body.get("mode", "headless")
                directory = body.get("directory", "").strip()
                description = body.get("description", "").strip()
                extra_args = body.get("extra_args", "").strip()

                if not directory:
                    self._send_json({"error": "directory is required"}, 400)
                    return

                if mode == "interactive":
                    # Client creates the screen session; we just register
                    agent_id = register_agent(directory, description, extra_args)
                else:
                    prompt = body.get("prompt", "").strip()
                    if not prompt:
                        self._send_json({"error": "prompt is required"}, 400)
                        return
                    if not os.path.isdir(directory):
                        self._send_json({"error": f"Directory does not exist: {directory}"}, 400)
                        return
                    agent_id = launch_agent(directory, prompt, description, extra_args)

                agent = get_agent(agent_id)
                self._send_json({"agent": agent}, 201)

            except Exception as e:
                self._send_json({"error": str(e)}, 500)

        elif path.endswith("/kill"):
            agent_id = path.split("/")[-2]
            ok, msg = kill_agent(agent_id)
            status = 200 if ok else 400
            self._send_json({"ok": ok, "message": msg}, status)

        elif path.endswith("/send"):
            agent_id = path.split("/")[-2]
            body = self._read_body()
            message = body.get("message", "").strip()
            if not message:
                self._send_json({"error": "message is required"}, 400)
                return
            ok, msg = send_to_agent(agent_id, message)
            status = 200 if ok else 400
            self._send_json({"ok": ok, "message": msg}, status)

        else:
            self._send_json({"error": "Not found"}, 404)


# ---------------------------------------------------------------------------
# Dashboard HTML
# ---------------------------------------------------------------------------

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>AgentControl</title>
<style>
  :root {
    --bg: #0d1117; --surface: #161b22; --border: #30363d;
    --text: #e6edf3; --text-dim: #8b949e; --accent: #58a6ff;
    --green: #3fb950; --red: #f85149; --yellow: #d29922;
    --font: -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif;
    --mono: 'SF Mono', SFMono-Regular, Consolas, 'Liberation Mono', Menlo, monospace;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: var(--font); background: var(--bg); color: var(--text); min-height: 100vh; }

  header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 16px 24px; border-bottom: 1px solid var(--border);
    background: var(--surface);
  }
  header h1 { font-size: 20px; font-weight: 600; }
  header h1 span { color: var(--accent); }

  .controls { display: flex; gap: 8px; align-items: center; }
  .controls select, .controls button {
    font-family: var(--font); font-size: 13px; padding: 6px 12px;
    border-radius: 6px; border: 1px solid var(--border); background: var(--surface);
    color: var(--text); cursor: pointer;
  }
  .controls button:hover { border-color: var(--accent); }
  .btn-primary { background: #238636 !important; border-color: #2ea043 !important; color: #fff !important; }
  .btn-primary:hover { background: #2ea043 !important; }
  .btn-danger { background: #da3633 !important; border-color: #f85149 !important; color: #fff !important; }
  .btn-danger:hover { background: #f85149 !important; }

  main { padding: 24px; max-width: 1400px; margin: 0 auto; }

  table { width: 100%; border-collapse: collapse; }
  th { text-align: left; padding: 8px 12px; font-size: 12px; font-weight: 600;
       color: var(--text-dim); text-transform: uppercase; letter-spacing: 0.5px;
       border-bottom: 1px solid var(--border); }
  td { padding: 10px 12px; font-size: 14px; border-bottom: 1px solid var(--border); }
  tr.clickable { cursor: pointer; }
  tr.clickable:hover { background: rgba(88, 166, 255, 0.05); }

  .status { display: inline-block; padding: 2px 8px; border-radius: 12px; font-size: 12px; font-weight: 500; }
  .status-running { background: rgba(63,185,80,0.15); color: var(--green); }
  .status-finished { background: rgba(139,148,158,0.15); color: var(--text-dim); }
  .status-killed { background: rgba(248,81,73,0.15); color: var(--red); }

  .modal-overlay {
    display: none; position: fixed; top: 0; left: 0; right: 0; bottom: 0;
    background: rgba(0,0,0,0.6); z-index: 100; align-items: center; justify-content: center;
  }
  .modal-overlay.active { display: flex; }
  .modal {
    background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
    padding: 24px; width: 560px; max-width: 90vw; max-height: 90vh; overflow-y: auto;
  }
  .modal h2 { font-size: 18px; margin-bottom: 16px; }
  .modal label { display: block; font-size: 13px; color: var(--text-dim); margin-bottom: 4px; margin-top: 12px; }
  .modal input, .modal textarea {
    width: 100%; padding: 8px 12px; font-size: 14px; font-family: var(--mono);
    border-radius: 6px; border: 1px solid var(--border); background: var(--bg);
    color: var(--text); resize: vertical;
  }
  .modal textarea { min-height: 100px; }
  .modal-actions { display: flex; gap: 8px; justify-content: flex-end; margin-top: 20px; }

  .detail-panel {
    display: none; position: fixed; top: 0; right: 0; width: 50vw; height: 100vh;
    background: var(--surface); border-left: 1px solid var(--border); z-index: 50;
    flex-direction: column; overflow: hidden;
  }
  .detail-panel.active { display: flex; }
  .detail-header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 16px 20px; border-bottom: 1px solid var(--border);
  }
  .detail-header h2 { font-size: 16px; }
  .detail-meta { padding: 12px 20px; font-size: 13px; color: var(--text-dim); border-bottom: 1px solid var(--border); }
  .detail-meta span { margin-right: 16px; }
  .log-container {
    flex: 1; overflow-y: auto; padding: 16px 20px; font-family: var(--mono);
    font-size: 12px; line-height: 1.6; white-space: pre-wrap; word-break: break-all;
    background: var(--bg);
  }
  .detail-footer {
    padding: 12px 20px; border-top: 1px solid var(--border);
    display: flex; gap: 8px;
  }
  .detail-footer input { flex: 1; }
  .detail-footer input, .detail-footer button {
    font-family: var(--font); font-size: 13px; padding: 6px 12px;
    border-radius: 6px; border: 1px solid var(--border); background: var(--bg); color: var(--text);
  }

  .empty { text-align: center; padding: 60px 20px; color: var(--text-dim); }
  .count-badge { font-size: 12px; color: var(--text-dim); margin-left: 8px; }
</style>
</head>
<body>

<header>
  <h1><span>&#9679;</span> AgentControl</h1>
  <div class="controls">
    <select id="filter">
      <option value="">All agents</option>
      <option value="running" selected>Running</option>
      <option value="finished">Finished</option>
      <option value="killed">Killed</option>
    </select>
    <select id="timeFilter">
      <option value="">All time</option>
      <option value="1">Last hour</option>
      <option value="6">Last 6 hours</option>
      <option value="24" selected>Last 24 hours</option>
      <option value="168">Last 7 days</option>
    </select>
    <button class="btn-primary" onclick="showLaunchModal()">+ New Agent</button>
  </div>
</header>

<main>
  <table>
    <thead>
      <tr>
        <th>ID</th>
        <th>Description</th>
        <th>Directory</th>
        <th>Status</th>
        <th>Started</th>
        <th>Duration</th>
        <th>Actions</th>
      </tr>
    </thead>
    <tbody id="agentTable">
      <tr><td colspan="7" class="empty">Loading...</td></tr>
    </tbody>
  </table>
</main>

<!-- Launch Modal -->
<div class="modal-overlay" id="launchModal">
  <div class="modal">
    <h2>Launch New Agent</h2>
    <label>Working Directory *</label>
    <input id="launchDir" type="text" placeholder="/path/to/project">
    <label>Prompt *</label>
    <textarea id="launchPrompt" placeholder="Describe what the agent should do..."></textarea>
    <label>Description (for dashboard)</label>
    <input id="launchDesc" type="text" placeholder="Fix login bug">
    <label>Extra CLI args</label>
    <input id="launchArgs" type="text" placeholder="--model sonnet">
    <div class="modal-actions">
      <button onclick="closeLaunchModal()">Cancel</button>
      <button class="btn-primary" onclick="launchAgent()">Launch Agent</button>
    </div>
  </div>
</div>

<!-- Detail Panel -->
<div class="detail-panel" id="detailPanel">
  <div class="detail-header">
    <h2 id="detailTitle">Agent</h2>
    <div>
      <button id="detailKillBtn" class="btn-danger" style="display:none" onclick="killFromDetail()">Kill</button>
      <button onclick="closeDetail()">Close</button>
    </div>
  </div>
  <div class="detail-meta" id="detailMeta"></div>
  <div class="log-container" id="logContainer"></div>
  <div class="detail-footer" id="detailFooter" style="display:none">
    <input id="sendInput" type="text" placeholder="Send follow-up message..." onkeydown="if(event.key==='Enter')sendMessage()">
    <button onclick="sendMessage()">Send</button>
  </div>
</div>

<script>
const API = '';
let currentAgent = null;
let refreshTimer = null;
let logRefreshTimer = null;

// --- Agent List ---

async function loadAgents() {
  const status = document.getElementById('filter').value;
  const since = document.getElementById('timeFilter').value;
  let url = `${API}/api/agents?`;
  if (status) url += `status=${status}&`;
  if (since) url += `since=${since}&`;

  try {
    const res = await fetch(url);
    const data = await res.json();
    renderAgents(data.agents);
  } catch (e) {
    console.error('Failed to load agents:', e);
  }
}

function renderAgents(agents) {
  const tbody = document.getElementById('agentTable');
  if (!agents.length) {
    tbody.innerHTML = '<tr><td colspan="7" class="empty">No agents found</td></tr>';
    return;
  }
  tbody.innerHTML = agents.map(a => {
    const started = new Date(a.start_time).toLocaleString();
    const duration = formatDuration(a.start_time, a.end_time);
    const dirShort = a.directory.split('/').slice(-2).join('/');
    const descDisplay = a.description || a.prompt.substring(0, 60) + (a.prompt.length > 60 ? '...' : '');
    return `
      <tr class="clickable" onclick="openDetail('${a.id}')">
        <td><code>${a.id}</code></td>
        <td>${escHtml(descDisplay)}</td>
        <td title="${escHtml(a.directory)}"><code>${escHtml(dirShort)}</code></td>
        <td><span class="status status-${a.status}">${a.status}</span></td>
        <td>${started}</td>
        <td>${duration}</td>
        <td>
          ${a.status === 'running' ? `<button class="btn-danger" onclick="event.stopPropagation(); killAgent('${a.id}')">Kill</button>` : ''}
        </td>
      </tr>`;
  }).join('');
}

function formatDuration(start, end) {
  const s = new Date(start);
  const e = end ? new Date(end) : new Date();
  const diff = Math.floor((e - s) / 1000);
  if (diff < 60) return diff + 's';
  if (diff < 3600) return Math.floor(diff / 60) + 'm ' + (diff % 60) + 's';
  const h = Math.floor(diff / 3600);
  const m = Math.floor((diff % 3600) / 60);
  return h + 'h ' + m + 'm';
}

function escHtml(s) {
  const d = document.createElement('div');
  d.textContent = s;
  return d.innerHTML;
}

// --- Launch ---

function showLaunchModal() {
  document.getElementById('launchModal').classList.add('active');
  document.getElementById('launchDir').focus();
}

function closeLaunchModal() {
  document.getElementById('launchModal').classList.remove('active');
}

async function launchAgent() {
  const directory = document.getElementById('launchDir').value.trim();
  const prompt = document.getElementById('launchPrompt').value.trim();
  const description = document.getElementById('launchDesc').value.trim();
  const extra_args = document.getElementById('launchArgs').value.trim();

  if (!directory || !prompt) { alert('Directory and prompt are required'); return; }

  try {
    const res = await fetch(`${API}/api/agents`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({directory, prompt, description, extra_args})
    });
    const data = await res.json();
    if (res.ok) {
      closeLaunchModal();
      document.getElementById('launchPrompt').value = '';
      document.getElementById('launchDesc').value = '';
      document.getElementById('launchArgs').value = '';
      loadAgents();
      openDetail(data.agent.id);
    } else {
      alert('Error: ' + (data.error || 'Unknown error'));
    }
  } catch (e) {
    alert('Failed to launch agent: ' + e.message);
  }
}

// --- Kill ---

async function killAgent(id) {
  if (!confirm('Kill agent ' + id + '?')) return;
  try {
    await fetch(`${API}/api/agents/${id}/kill`, {method: 'POST'});
    loadAgents();
    if (currentAgent === id) refreshDetail();
  } catch (e) {
    alert('Failed to kill agent: ' + e.message);
  }
}

function killFromDetail() {
  if (currentAgent) killAgent(currentAgent);
}

// --- Detail Panel ---

async function openDetail(id) {
  currentAgent = id;
  document.getElementById('detailPanel').classList.add('active');
  refreshDetail();
  if (logRefreshTimer) clearInterval(logRefreshTimer);
  logRefreshTimer = setInterval(refreshDetail, 3000);
}

function closeDetail() {
  currentAgent = null;
  document.getElementById('detailPanel').classList.remove('active');
  if (logRefreshTimer) { clearInterval(logRefreshTimer); logRefreshTimer = null; }
}

async function refreshDetail() {
  if (!currentAgent) return;
  try {
    const res = await fetch(`${API}/api/agents/${currentAgent}`);
    const a = await res.json();
    if (a.error) { closeDetail(); return; }

    document.getElementById('detailTitle').textContent = a.description || 'Agent ' + a.id;

    const started = new Date(a.start_time).toLocaleString();
    const duration = formatDuration(a.start_time, a.end_time);
    document.getElementById('detailMeta').innerHTML =
      `<span>ID: <code>${a.id}</code></span>` +
      `<span>Status: <span class="status status-${a.status}">${a.status}</span></span>` +
      `<span>Dir: <code>${escHtml(a.directory)}</code></span>` +
      `<span>Started: ${started}</span>` +
      `<span>Duration: ${duration}</span>`;

    const killBtn = document.getElementById('detailKillBtn');
    killBtn.style.display = a.status === 'running' ? 'inline-block' : 'none';

    const footer = document.getElementById('detailFooter');
    footer.style.display = a.status === 'running' ? 'flex' : 'none';

    const logEl = document.getElementById('logContainer');
    const wasAtBottom = logEl.scrollTop + logEl.clientHeight >= logEl.scrollHeight - 20;
    logEl.textContent = formatLog(a.log || '');
    if (wasAtBottom) logEl.scrollTop = logEl.scrollHeight;

  } catch (e) {
    console.error('Failed to refresh detail:', e);
  }
}

function formatLog(raw) {
  // Try to parse stream-json lines and extract readable content
  const lines = raw.split('\n');
  let output = [];
  for (const line of lines) {
    if (!line.trim()) continue;
    try {
      const obj = JSON.parse(line);
      if (obj.type === 'assistant' && obj.message) {
        // Extract text from content blocks
        if (obj.message.content) {
          for (const block of obj.message.content) {
            if (block.type === 'text') output.push(block.text);
            else if (block.type === 'tool_use') output.push(`[Tool: ${block.name}]`);
          }
        }
      } else if (obj.type === 'result') {
        if (obj.result) output.push('\n--- Result ---\n' + obj.result);
      } else if (obj.type === 'error') {
        output.push('[ERROR] ' + (obj.error?.message || JSON.stringify(obj)));
      } else if (obj.type === 'system') {
        // skip system messages
      } else {
        // Show raw for unknown types
        output.push(line);
      }
    } catch {
      // Not JSON, show as-is
      output.push(line);
    }
  }
  return output.join('\n');
}

// --- Send message ---

async function sendMessage() {
  if (!currentAgent) return;
  const input = document.getElementById('sendInput');
  const message = input.value.trim();
  if (!message) return;
  input.value = '';

  try {
    await fetch(`${API}/api/agents/${currentAgent}/send`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({message})
    });
  } catch (e) {
    alert('Failed to send message: ' + e.message);
  }
}

// --- Init ---

document.getElementById('filter').addEventListener('change', loadAgents);
document.getElementById('timeFilter').addEventListener('change', loadAgents);

// Close modal on overlay click
document.getElementById('launchModal').addEventListener('click', function(e) {
  if (e.target === this) closeLaunchModal();
});

// Close detail on Escape
document.addEventListener('keydown', function(e) {
  if (e.key === 'Escape') {
    closeLaunchModal();
    closeDetail();
  }
});

// Initial load and auto-refresh
loadAgents();
refreshTimer = setInterval(loadAgents, 5000);
</script>
</body>
</html>
"""

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    init_db()

    # Start background poller
    poller = threading.Thread(target=poll_agent_status, daemon=True)
    poller.start()

    class ReusableHTTPServer(HTTPServer):
        allow_reuse_address = True

    server = ReusableHTTPServer(("0.0.0.0", PORT), AgentHandler)
    print(f"AgentControl server running on http://0.0.0.0:{PORT}")
    print(f"Database: {DB_PATH}")
    print(f"Logs: {LOG_DIR}")

    # Graceful shutdown on SIGTERM/SIGINT
    def shutdown(sig, frame):
        print("\nShutting down...")
        server.shutdown()
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
