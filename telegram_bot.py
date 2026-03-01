#!/usr/bin/env python3
"""
AgentControl Telegram Bot — bridges Telegram <-> AgentControl API.

Uses forum topics in a Telegram group: one topic per agent session.
Stdlib only (urllib + json). Polling-based (no webhook dependencies).

Setup:
    1. Create a bot via @BotFather, get the token
    2. Create a Telegram group, enable forum topics (Group Settings > Topics)
    3. Add the bot to the group as admin
    4. Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in ~/.agentcontrol/config
    5. Run: python3 telegram_bot.py

Commands (in Telegram):
    /launch <dir> <prompt>  — Launch a headless agent
    /list                   — List running agents
    /kill <id>              — Kill an agent
    /status <id>            — Show agent details
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def load_config():
    """Load config from environment and ~/.agentcontrol/config."""
    config_path = os.path.expanduser("~/.agentcontrol/config")
    if os.path.exists(config_path):
        with open(config_path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    # Handle bash-style variable assignment
                    key, _, val = line.partition("=")
                    key = key.strip()
                    val = val.strip().strip('"').strip("'")
                    # Only set if not already in env (env takes precedence)
                    if key not in os.environ:
                        # Expand $HOME and ${var:-default} patterns
                        val = val.replace("$HOME", os.path.expanduser("~"))
                        os.environ[key] = val

load_config()

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
AGENTCONTROL_HOST = os.environ.get("AGENTCONTROL_HOST", "localhost")
AGENTCONTROL_PORT = os.environ.get("AGENTCONTROL_PORT", "8888")
API_BASE = f"http://{AGENTCONTROL_HOST}:{AGENTCONTROL_PORT}"

POLL_INTERVAL = 2  # seconds between Telegram update polls
LOG_POLL_INTERVAL = 5  # seconds between agent log polls

# Track: topic_id -> agent_id, agent_id -> topic_id, last seen log length
_topic_agents = {}  # message_thread_id -> agent_id
_agent_topics = {}  # agent_id -> message_thread_id
_agent_log_offsets = {}  # agent_id -> last seen log length


# ---------------------------------------------------------------------------
# Telegram API helpers
# ---------------------------------------------------------------------------

def tg_request(method, data=None):
    """Make a Telegram Bot API request."""
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    if data is not None:
        body = json.dumps(data).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    else:
        req = urllib.request.Request(url)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode() if e.fp else ""
        print(f"[tg] HTTP {e.code}: {body}", file=sys.stderr)
        return {"ok": False, "description": body}
    except Exception as e:
        print(f"[tg] Request error: {e}", file=sys.stderr)
        return {"ok": False, "description": str(e)}


def tg_send(text, topic_id=None):
    """Send a message to the Telegram group, optionally in a topic."""
    data = {
        "chat_id": CHAT_ID,
        "text": text[:4096],  # Telegram message limit
        "parse_mode": "Markdown",
    }
    if topic_id:
        data["message_thread_id"] = topic_id
    return tg_request("sendMessage", data)


def tg_create_topic(name):
    """Create a forum topic in the group."""
    result = tg_request("createForumTopic", {
        "chat_id": CHAT_ID,
        "name": name[:128],
    })
    if result.get("ok"):
        return result["result"]["message_thread_id"]
    print(f"[tg] Failed to create topic: {result}", file=sys.stderr)
    return None


# ---------------------------------------------------------------------------
# AgentControl API helpers
# ---------------------------------------------------------------------------

def ac_request(method, path, data=None):
    """Make an AgentControl API request."""
    url = f"{API_BASE}{path}"
    if data is not None:
        body = json.dumps(data).encode()
        req = urllib.request.Request(url, data=body, method=method,
                                     headers={"Content-Type": "application/json"})
    else:
        req = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode())
    except Exception as e:
        return {"error": str(e)}


def ac_launch(directory, prompt, description=""):
    """Launch a headless agent."""
    return ac_request("POST", "/api/agents", {
        "directory": directory,
        "prompt": prompt,
        "description": description or f"Telegram: {prompt[:50]}",
        "mode": "headless",
    })


def ac_list(status=None):
    """List agents."""
    path = "/api/agents"
    if status:
        path += f"?status={status}"
    return ac_request("GET", path)


def ac_kill(agent_id):
    """Kill an agent."""
    return ac_request("POST", f"/api/agents/{agent_id}/kill")


def ac_status(agent_id):
    """Get agent status with log."""
    return ac_request("GET", f"/api/agents/{agent_id}")


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------

def handle_launch(text, topic_id=None):
    """Handle /launch <dir> <prompt>"""
    parts = text.split(None, 2)
    if len(parts) < 3:
        tg_send("Usage: `/launch <directory> <prompt>`\nExample: `/launch ~/dev/myapp Fix the login bug`", topic_id)
        return

    directory = parts[1]
    prompt = parts[2]

    tg_send(f"Launching agent in `{directory}`...", topic_id)

    result = ac_launch(directory, prompt)
    if "error" in result:
        tg_send(f"Error: {result['error']}", topic_id)
        return

    agent = result.get("agent", {})
    agent_id = agent.get("id", "unknown")

    # Create a forum topic for this agent
    topic_name = f"Agent {agent_id}: {prompt[:60]}"
    new_topic_id = tg_create_topic(topic_name)

    if new_topic_id:
        _topic_agents[new_topic_id] = agent_id
        _agent_topics[agent_id] = new_topic_id
        _agent_log_offsets[agent_id] = 0
        tg_send(
            f"Agent launched: `{agent_id}`\n"
            f"Directory: `{directory}`\n"
            f"Prompt: {prompt}\n\n"
            f"Output will stream to this topic.",
            new_topic_id,
        )
    else:
        tg_send(f"Agent launched: `{agent_id}`\nUse `/status {agent_id}` to check progress.", topic_id)


def handle_list(text, topic_id=None):
    """Handle /list"""
    result = ac_list()
    agents = result.get("agents", [])
    if not agents:
        tg_send("No agents found.", topic_id)
        return

    lines = ["*Active Agents:*\n"]
    for a in agents[:20]:
        desc = a.get("description", "") or a.get("prompt", "")[:40]
        status = a.get("status", "?")
        emoji = {"running": "🟢", "finished": "⚪", "killed": "🔴"}.get(status, "❓")
        lines.append(f"{emoji} `{a['id']}` — {status} — {desc}")

    tg_send("\n".join(lines), topic_id)


def handle_kill(text, topic_id=None):
    """Handle /kill <id>"""
    parts = text.split()
    if len(parts) < 2:
        tg_send("Usage: `/kill <agent_id>`", topic_id)
        return

    agent_id = parts[1]
    result = ac_kill(agent_id)
    msg = result.get("message", result.get("error", "Unknown response"))
    tg_send(f"Kill `{agent_id}`: {msg}", topic_id)


def handle_status(text, topic_id=None):
    """Handle /status <id>"""
    parts = text.split()
    if len(parts) < 2:
        tg_send("Usage: `/status <agent_id>`", topic_id)
        return

    agent_id = parts[1]
    result = ac_status(agent_id)
    if "error" in result:
        tg_send(f"Error: {result['error']}", topic_id)
        return

    status = result.get("status", "?")
    desc = result.get("description", "")
    directory = result.get("directory", "")
    started = result.get("start_time", "")[:19].replace("T", " ")
    ended = result.get("end_time", "")
    if ended:
        ended = ended[:19].replace("T", " ")

    msg = (
        f"*Agent {agent_id}*\n"
        f"Status: {status}\n"
        f"Description: {desc}\n"
        f"Directory: `{directory}`\n"
        f"Started: {started}\n"
    )
    if ended:
        msg += f"Ended: {ended}\n"

    tg_send(msg, topic_id)


# ---------------------------------------------------------------------------
# Log streaming to topics
# ---------------------------------------------------------------------------

def poll_agent_logs():
    """Check for new log output from agents with active topics and post updates."""
    for agent_id, topic_id in list(_agent_topics.items()):
        result = ac_status(agent_id)
        if "error" in result:
            continue

        log = result.get("log", "")
        prev_offset = _agent_log_offsets.get(agent_id, 0)

        if len(log) <= prev_offset:
            # Check if agent finished
            if result.get("status") in ("finished", "killed"):
                if agent_id in _agent_topics:
                    status = result.get("status")
                    tg_send(f"Agent `{agent_id}` {status}.", topic_id)
                    del _agent_topics[agent_id]
            continue

        # Extract new content
        new_content = log[prev_offset:]
        _agent_log_offsets[agent_id] = len(log)

        # Parse stream-json and extract readable text
        output_parts = []
        for line in new_content.split("\n"):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                msg_type = obj.get("type", "")
                if msg_type == "assistant" and obj.get("message", {}).get("content"):
                    for block in obj["message"]["content"]:
                        if block.get("type") == "text":
                            output_parts.append(block["text"])
                        elif block.get("type") == "tool_use":
                            output_parts.append(f"[Tool: {block.get('name', '')}]")
                elif msg_type == "result":
                    if obj.get("result"):
                        output_parts.append(f"\n--- Result ---\n{obj['result']}")
                elif msg_type == "error":
                    err = obj.get("error", {})
                    output_parts.append(f"[ERROR] {err.get('message', str(err))}")
            except json.JSONDecodeError:
                if line:
                    output_parts.append(line)

        if output_parts:
            text = "\n".join(output_parts)
            # Split long messages
            while text:
                chunk = text[:4000]
                text = text[4000:]
                tg_send(f"```\n{chunk}\n```", topic_id)


# ---------------------------------------------------------------------------
# Main polling loop
# ---------------------------------------------------------------------------

def main():
    if "--help" in sys.argv or "-h" in sys.argv:
        print(__doc__)
        sys.exit(0)

    if not BOT_TOKEN:
        print("Error: TELEGRAM_BOT_TOKEN not set.", file=sys.stderr)
        print("Set it in ~/.agentcontrol/config or as an environment variable.", file=sys.stderr)
        sys.exit(1)
    if not CHAT_ID:
        print("Error: TELEGRAM_CHAT_ID not set.", file=sys.stderr)
        print("Set it in ~/.agentcontrol/config or as an environment variable.", file=sys.stderr)
        sys.exit(1)

    # Verify bot token
    me = tg_request("getMe")
    if not me.get("ok"):
        print(f"Error: invalid bot token. Response: {me}", file=sys.stderr)
        sys.exit(1)
    bot_name = me["result"].get("username", "unknown")
    print(f"Telegram bot @{bot_name} started")
    print(f"AgentControl API: {API_BASE}")
    print(f"Chat ID: {CHAT_ID}")

    offset = 0
    last_log_poll = 0

    while True:
        try:
            # Poll for Telegram updates
            updates = tg_request("getUpdates", {
                "offset": offset,
                "timeout": POLL_INTERVAL,
                "allowed_updates": ["message"],
            })

            if updates.get("ok"):
                for update in updates.get("result", []):
                    offset = update["update_id"] + 1
                    msg = update.get("message", {})
                    text = msg.get("text", "")
                    topic_id = msg.get("message_thread_id")

                    if not text:
                        continue

                    # Route commands
                    if text.startswith("/launch"):
                        handle_launch(text, topic_id)
                    elif text.startswith("/list"):
                        handle_list(text, topic_id)
                    elif text.startswith("/kill"):
                        handle_kill(text, topic_id)
                    elif text.startswith("/status"):
                        handle_status(text, topic_id)
                    elif text.startswith("/help") or text.startswith("/start"):
                        tg_send(
                            "*AgentControl Bot*\n\n"
                            "Commands:\n"
                            "`/launch <dir> <prompt>` — Launch a headless agent\n"
                            "`/list` — List all agents\n"
                            "`/kill <id>` — Kill an agent\n"
                            "`/status <id>` — Show agent details\n",
                            topic_id,
                        )
                    elif topic_id and topic_id in _topic_agents:
                        # Message in an agent topic — forward to agent
                        agent_id = _topic_agents[topic_id]
                        result = ac_request("POST", f"/api/agents/{agent_id}/send", {"message": text})
                        if result.get("ok"):
                            tg_send(f"Message sent to agent `{agent_id}`.", topic_id)
                        else:
                            tg_send(f"Failed to send: {result.get('message', result.get('error', ''))}", topic_id)

            # Periodically poll agent logs for streaming to topics
            now = time.time()
            if now - last_log_poll >= LOG_POLL_INTERVAL and _agent_topics:
                poll_agent_logs()
                last_log_poll = now

        except KeyboardInterrupt:
            print("\nShutting down...")
            break
        except Exception as e:
            print(f"[main] Error: {e}", file=sys.stderr)
            time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
