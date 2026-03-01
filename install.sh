#!/bin/bash
# AgentControl installer
# Copies the agent CLI to your PATH and sets up ~/.agentcontrol/

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
CONFIG_DIR="$HOME/.agentcontrol"

# Determine install location
if [[ -w /usr/local/bin ]]; then
    INSTALL_DIR="/usr/local/bin"
else
    INSTALL_DIR="$HOME/.local/bin"
    mkdir -p "$INSTALL_DIR"
fi

echo "Installing AgentControl CLI..."

# Copy agent.sh as 'agent'
cp "$SCRIPT_DIR/agent.sh" "$INSTALL_DIR/agent"
chmod +x "$INSTALL_DIR/agent"
echo "  Installed: $INSTALL_DIR/agent"

# Create config directory
mkdir -p "$CONFIG_DIR"

# Copy config template if no config exists
if [[ ! -f "$CONFIG_DIR/config" ]]; then
    cp "$SCRIPT_DIR/config.example" "$CONFIG_DIR/config"
    echo "  Created:   $CONFIG_DIR/config"
else
    echo "  Config already exists: $CONFIG_DIR/config (not overwritten)"
fi

echo ""
echo "Done! Next steps:"
echo ""

# Check if install dir is in PATH
if ! echo "$PATH" | tr ':' '\n' | grep -qx "$INSTALL_DIR"; then
    echo "  1. Add $INSTALL_DIR to your PATH:"
    echo "       export PATH=\"$INSTALL_DIR:\$PATH\""
    echo ""
    echo "  2. Edit $CONFIG_DIR/config with your server settings"
else
    echo "  1. Edit $CONFIG_DIR/config with your server settings"
fi

echo ""
echo "  Then start the server and launch a session:"
echo "    python3 server.py &"
echo "    agent ~/dev/myproject"
