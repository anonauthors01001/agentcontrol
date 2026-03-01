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

## API Reference

All endpoints are relative to `http://<host>:<port>`.

| Method | Endpoint                    | Description                        |
|--------|-----------------------------|------------------------------------|
| GET    | `/`                        | Web dashboard                      |
| GET    | `/api/agents`              | List agents (query: `status`, `since`) |
| GET    | `/api/agents/<id>`         | Get agent details + log            |
| POST   | `/api/agents`              | Launch or register an agent        |
| POST   | `/api/agents/<id>/kill`    | Kill a running agent               |
| POST   | `/api/agents/<id>/send`    | Send a message to a running agent  |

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

| Variable               | Default                     | Description                              |
|------------------------|-----------------------------|------------------------------------------|
| `AGENTCONTROL_HOST`    | `localhost`                 | Hostname of the AgentControl server      |
| `AGENTCONTROL_PORT`    | `8888`                      | HTTP API port                            |
| `AGENTCONTROL_REMOTE`  | *(empty)*                   | SSH target for remote mode (e.g. `user@host`) |
| `AGENTCONTROL_DIR`     | `~/.agentcontrol`           | Local state/log directory                |
| `AGENTCONTROL_CONFIG`  | `~/.agentcontrol/config`    | Path to config file                      |
| `AGENTCONTROL_SERVER`  | `server.py` (next to scripts) | Path to `server.py` (for keepalive/watchdog) |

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
