# AgentControl

A lightweight server + CLI for launching, monitoring, and managing persistent [Claude Code](https://docs.anthropic.com/en/docs/claude-code) sessions. Sessions run in GNU `screen` and survive SSH disconnects.

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│  Your laptop / workstation                                      │
│                                                                 │
│   agent launch ~/dev/proj       agent list --status running     │
│       │                              │                          │
│       └──────── HTTP API ────────────┘                          │
│                    │                                            │
└────────────────────│────────────────────────────────────────────┘
                     │  (or SSH for interactive sessions)
                     ▼
┌─────────────────────────────────────────────────────────────────┐
│  Server machine (or localhost)                                   │
│                                                                 │
│   server.py (:8888)          ┌───────────────────────┐          │
│     • REST API               │  screen: agent-abc123 │          │
│     • Web dashboard          │    └─ claude ...       │          │
│     • SQLite state           │                       │          │
│     • Status poller          │  screen: agent-def456 │          │
│                              │    └─ claude ...       │          │
│                              └───────────────────────┘          │
└─────────────────────────────────────────────────────────────────┘
```

## Prerequisites

- **Python 3.6+** (stdlib only — no pip packages)
- **GNU screen** (`apt install screen` / `brew install screen`)
- **curl** (used by the CLI and keep-alive scripts)
- **Claude Code CLI** installed on the server (`claude` must be in `$PATH`)

## Quick Start

```bash
# On the server
git clone https://github.com/anonauthors01001/agentcontrol.git
cd agentcontrol
python3 server.py &

# On your workstation (or same machine)
./install.sh            # copies `agent` to your PATH
agent ~/dev/myproject   # launch a session
```

## Server Setup

### 1. Clone and start

```bash
git clone https://github.com/anonauthors01001/agentcontrol.git
cd agentcontrol
python3 server.py
```

The server listens on `0.0.0.0:8888` by default. Open `http://<host>:8888` for the web dashboard.

### 2. Keep it running

**Option A — keepalive loop** (simplest):

```bash
nohup ./keepalive.sh &
```

Polls every 30 seconds, restarts the server if it's down.

**Option B — cron watchdog** (recommended for production):

```bash
# Add to crontab (crontab -e):
* * * * * /path/to/agentcontrol/watchdog.sh
```

Runs every minute, restarts the server if it's unresponsive.

## Client Setup

### 1. Install

```bash
./install.sh
```

This copies `agent` to `~/.local/bin` (or `/usr/local/bin` with `sudo`), creates `~/.agentcontrol/`, and sets up a default config file.

Or manually:

```bash
cp agent.sh /usr/local/bin/agent
chmod +x /usr/local/bin/agent
mkdir -p ~/.agentcontrol
cp config.example ~/.agentcontrol/config
```

### 2. Configure

Edit `~/.agentcontrol/config`:

```bash
# Point to the machine running server.py
AGENTCONTROL_HOST="your-server.local"
AGENTCONTROL_PORT="8888"

# For remote mode: SSH into the server to run screen sessions
AGENTCONTROL_REMOTE="user@your-server.local"
```

For **local mode** (server and client on the same machine), leave `AGENTCONTROL_REMOTE` empty.

### 3. SSH keys (remote mode only)

```bash
ssh-copy-id user@your-server.local
```

This allows `agent` to SSH without a password prompt.

## Usage

### Launch a session

```bash
agent ~/dev/myproject                        # start in a directory
agent --desc "Fix auth" ~/dev/webapp         # with a dashboard label
agent ~/dev/api --model sonnet               # pass flags to claude
agent ~/dev/api -- --allowedTools "Bash,Read" # flags after --
agent --profile openrouter ~/dev/api         # use a specific profile
agent --continue-from abc123 ~/dev/proj      # continue previous work
agent                                        # launch in remote ~/
```

After launching, you're in a live Claude Code terminal. Detach without stopping: **Ctrl+A, D**.

### Reattach

```bash
agent attach <id>
```

### List sessions

```bash
agent list                         # all sessions
agent list --status running        # active only
agent list --since 24              # last 24 hours
```

### Show session details

```bash
agent show <id>
```

### View logs (headless agents)

```bash
agent logs <id>
```

### View thinking/reasoning

```bash
agent thinking <id>                # show captured thinking blocks
```

### View session context

```bash
agent context <id>                 # show portable context summary
```

### Scrollback

```bash
agent scrollback <id>              # last 200 lines of scrollback
agent scrollback <id> 500          # last 500 lines
agent scrollback <id> all          # full scrollback buffer
```

Screen sessions are launched with a 50,000-line scrollback buffer and screen logging enabled. You can also:

- Use screen's built-in scroll mode: **Ctrl+A, [** then arrow keys or PgUp/PgDn
- Tail the screen log: `tail -f ~/.agentcontrol/sessions/<id>/screen.log`

### Kill a session

```bash
agent kill <id>
```

### Web dashboard

Open `http://<AGENTCONTROL_HOST>:8888` in a browser. From there you can:

- View all sessions with status, duration, and description
- Launch headless agents with a prompt
- View streaming logs
- Send follow-up messages to running agents
- Kill agents

## Profiles (Provider/Account Switching)

Profiles let you switch between different Claude accounts, API keys, or even non-Anthropic models (via proxy).

### Setup

```bash
agent profiles create my-account   # interactive setup
agent profiles list                # see all profiles
agent profiles switch my-account   # set as default
```

### Usage

```bash
agent --profile openrouter ~/dev/proj   # launch with specific profile
agent ~/dev/proj                        # uses default profile if set
```

### Profile types

**Claude Max accounts** — each profile gets its own OAuth config directory:

```bash
# In ~/.agentcontrol/profiles/claude-max-2.env:
CLAUDE_CONFIG_DIR="$HOME/.claude-profiles/claude-max-2"

# Then authenticate once:
CLAUDE_CONFIG_DIR=$HOME/.claude-profiles/claude-max-2 claude auth login
```

**API keys (OpenRouter, LiteLLM)** — route through any OpenAI-compatible proxy:

```bash
# In ~/.agentcontrol/profiles/openrouter.env:
ANTHROPIC_API_KEY="sk-or-v1-your-key"
ANTHROPIC_BASE_URL="https://openrouter.ai/api/v1"
ANTHROPIC_MODEL="openai/gpt-4o"
```

See `profiles.example/` for sample profile files.

## Session Memory

Agent sessions are automatically persisted to `~/.agentcontrol/sessions/<id>/`:

| File | Description |
|------|-------------|
| `transcript.jsonl` | Parsed conversation (assistant/user/tool turns) |
| `thinking.jsonl` | Extracted reasoning/thinking blocks |
| `context.md` | Portable summary for feeding to new models |
| `raw.log` | Raw stream-json output |
| `screen.log` | Screen terminal log (interactive sessions) |

### How it works

- **Headless agents**: Output is captured as stream-json. On agent finish, the poller parses the log into structured transcript and generates `context.md`.
- **Interactive agents**: Screen logging captures raw terminal output to `screen.log`.
- **On demand**: Run `agent context <id>` or `agent thinking <id>` to generate/view session data at any time.

### Continuing work across sessions

```bash
agent --continue-from <previous_id> ~/dev/proj
```

This reads `context.md` from the previous session and passes it as the initial prompt, giving the new session full context of what was accomplished.

## Telegram Bot

Bridge Telegram <-> AgentControl for managing agents from your phone.

### Setup

1. Create a bot via [@BotFather](https://t.me/BotFather)
2. Create a Telegram group and enable forum topics (Group Settings > Topics)
3. Add the bot to the group as admin
4. Get the group's chat ID (e.g., send a message, then check `https://api.telegram.org/bot<TOKEN>/getUpdates`)
5. Configure:

```bash
# In ~/.agentcontrol/config:
TELEGRAM_BOT_TOKEN="your-bot-token"
TELEGRAM_CHAT_ID="-100xxxxxxxxxx"
```

6. Run:

```bash
python3 telegram_bot.py
```

### Commands

| Command | Description |
|---------|-------------|
| `/launch <dir> <prompt>` | Launch a headless agent |
| `/list` | List all agents |
| `/kill <id>` | Kill an agent |
| `/status <id>` | Show agent details |

Each launched agent gets its own forum topic. Messages in a topic are forwarded to the agent, and agent output streams back to the topic.

## Context Management

Claude Code handles context window management natively:

- **Auto-compaction**: Triggers automatically at ~83.5% context usage. The conversation is summarized and compressed.
- **Manual compact**: Use `/compact` inside a Claude Code session to compress immediately, optionally with a focus: `/compact focus on the auth changes`
- **Rewind**: Use `/rewind` to undo the last assistant turn if it went off-track.
- **CLAUDE.md**: Place project instructions in `CLAUDE.md` at your repo root. Claude Code loads this automatically on every session. Use it for coding standards, architecture notes, and project-specific instructions.
- **AGENTS.md**: Emerging standard for agent-readable project metadata. Compatible with AgentControl sessions.
- **MCP**: Claude Code supports [Model Context Protocol](https://modelcontextprotocol.io/) servers for extending tool capabilities (databases, APIs, custom tools).

## API Reference

All endpoints are relative to `http://<host>:<port>`.

| Method | Endpoint                         | Description                        |
|--------|----------------------------------|------------------------------------|
| GET    | `/`                             | Web dashboard                      |
| GET    | `/api/agents`                   | List agents (query: `status`, `since`) |
| GET    | `/api/agents/<id>`              | Get agent details + log            |
| GET    | `/api/agents/<id>/thinking`     | Get thinking/reasoning blocks      |
| GET    | `/api/agents/<id>/context`      | Get/generate portable context      |
| GET    | `/api/agents/<id>/transcript`   | Get parsed conversation transcript |
| POST   | `/api/agents`                   | Launch or register an agent        |
| POST   | `/api/agents/<id>/kill`         | Kill a running agent               |
| POST   | `/api/agents/<id>/send`         | Send a message to a running agent  |

### POST `/api/agents` body

```json
{
  "directory": "/path/to/project",
  "prompt": "Fix the login bug",
  "description": "Optional dashboard label",
  "extra_args": "--model sonnet",
  "mode": "headless"
}
```

Set `mode` to `"interactive"` to register a session without launching (used by the CLI client).

## Configuration Reference

All settings can be set in `~/.agentcontrol/config` or as environment variables. The config file is sourced by bash, so use `KEY=value` syntax.

| Variable                      | Default                        | Description                              |
|-------------------------------|--------------------------------|------------------------------------------|
| `AGENTCONTROL_HOST`           | `localhost`                    | Hostname of the AgentControl server      |
| `AGENTCONTROL_PORT`           | `8888`                         | HTTP API port                            |
| `AGENTCONTROL_REMOTE`         | *(empty)*                      | SSH target for remote mode (e.g. `user@host`) |
| `AGENTCONTROL_DIR`            | `~/.agentcontrol`              | Local state/log directory                |
| `AGENTCONTROL_CONFIG`         | `~/.agentcontrol/config`       | Path to config file                      |
| `AGENTCONTROL_SERVER`         | `server.py` (next to scripts)  | Path to `server.py` (for keepalive/watchdog) |
| `AGENTCONTROL_DEFAULT_PROFILE`| *(empty)*                      | Default profile name for new sessions    |
| `AGENTCONTROL_PROFILES_DIR`   | `~/.agentcontrol/profiles`     | Directory containing profile `.env` files |
| `TELEGRAM_BOT_TOKEN`          | *(empty)*                      | Telegram bot API token (from @BotFather) |
| `TELEGRAM_CHAT_ID`            | *(empty)*                      | Telegram group chat ID (with forum topics) |

## Troubleshooting

**Server won't start / port in use**

```bash
lsof -i :8888              # find what's using the port
kill <pid>                  # stop it
python3 server.py           # restart
```

**"server unreachable" from the CLI**

- Check that `server.py` is running on the server machine
- Verify `AGENTCONTROL_HOST` and `AGENTCONTROL_PORT` in your config
- Test connectivity: `curl http://<host>:8888/api/agents`

**Can't attach to a session**

- The session may have finished. Check: `agent list --status running`
- In remote mode, ensure SSH key auth is working: `ssh user@host`

**Claude not found on server**

- Ensure `claude` is in the server's `$PATH`
- The CLI adds `~/.local/bin` to `$PATH` automatically

**Screen not installed**

```bash
# Debian/Ubuntu
sudo apt install screen

# macOS
brew install screen
```

## License

MIT
