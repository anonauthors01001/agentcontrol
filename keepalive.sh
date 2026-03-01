#!/bin/bash
# Keep-alive daemon for agentcontrol server
# Usage: nohup ./keepalive.sh &

# Source user config if it exists
AGENTCONTROL_CONFIG="${AGENTCONTROL_CONFIG:-$HOME/.agentcontrol/config}"
[[ -f "$AGENTCONTROL_CONFIG" ]] && source "$AGENTCONTROL_CONFIG"

AGENTCONTROL_DIR="${AGENTCONTROL_DIR:-$HOME/.agentcontrol}"
SERVER="${AGENTCONTROL_SERVER:-$(dirname "$0")/server.py}"
LOGFILE="${AGENTCONTROL_DIR}/server.log"
PORT="${AGENTCONTROL_PORT:-8888}"

while true; do
    if ! curl -s --max-time 3 "http://localhost:$PORT/api/agents" >/dev/null 2>&1; then
        echo "$(date): server down, restarting..." >> "$LOGFILE"

        # Kill any zombie holding the port
        pid=$(lsof -ti ":$PORT" 2>/dev/null)
        if [[ -n "$pid" ]]; then
            kill "$pid" 2>/dev/null; sleep 1
            kill -9 "$pid" 2>/dev/null; sleep 1
        fi

        /usr/bin/python3 "$SERVER" >> "$LOGFILE" 2>&1 &
        echo "$(date): restarted with PID $!" >> "$LOGFILE"
    fi
    sleep 30
done
