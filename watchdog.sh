#!/bin/bash
# Watchdog for agentcontrol server - ensures it stays running 24/7
# Called by cron every minute.

# Source user config if it exists
AGENTCONTROL_CONFIG="${AGENTCONTROL_CONFIG:-$HOME/.agentcontrol/config}"
[[ -f "$AGENTCONTROL_CONFIG" ]] && source "$AGENTCONTROL_CONFIG"

AGENTCONTROL_DIR="${AGENTCONTROL_DIR:-$HOME/.agentcontrol}"
PIDFILE="${AGENTCONTROL_DIR}/server.pid"
LOGFILE="${AGENTCONTROL_DIR}/server.log"
SERVER="${AGENTCONTROL_SERVER:-$(dirname "$0")/server.py}"
PORT="${AGENTCONTROL_PORT:-8888}"

# Check if server is responding
if curl -s --max-time 3 "http://localhost:$PORT/api/agents" >/dev/null 2>&1; then
    exit 0
fi

# Server is down - log and restart
echo "$(date): server down, restarting..." >> "$LOGFILE"

# Kill any zombie process holding the port
pid=$(lsof -ti ":$PORT" 2>/dev/null)
if [[ -n "$pid" ]]; then
    kill "$pid" 2>/dev/null
    sleep 1
    kill -9 "$pid" 2>/dev/null
    sleep 1
fi

nohup /usr/bin/python3 "$SERVER" >> "$LOGFILE" 2>&1 &
echo $! > "$PIDFILE"
echo "$(date): restarted with PID $!" >> "$LOGFILE"
