#!/bin/bash
# Tests for agent.sh — verifies subcommand dispatch, help, and profile management.
# Run: bash test_agent.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
AGENT="$SCRIPT_DIR/agent.sh"
PASS=0
FAIL=0
ERRORS=""

# Use a temp config to avoid affecting real config
export AGENTCONTROL_CONFIG="/tmp/agentcontrol_test_config_$$"
export AGENTCONTROL_PROFILES_DIR="/tmp/agentcontrol_test_profiles_$$"
export AGENTCONTROL_HOST="localhost"
export AGENTCONTROL_PORT="19999"  # unlikely to have a server running
export AGENTCONTROL_REMOTE=""

# Create minimal config
echo 'AGENTCONTROL_HOST="localhost"' > "$AGENTCONTROL_CONFIG"
echo 'AGENTCONTROL_PORT="19999"' >> "$AGENTCONTROL_CONFIG"
echo 'AGENTCONTROL_REMOTE=""' >> "$AGENTCONTROL_CONFIG"

cleanup() {
    rm -f "$AGENTCONTROL_CONFIG"
    rm -rf "$AGENTCONTROL_PROFILES_DIR"
}
trap cleanup EXIT

assert_ok() {
    local desc="$1"
    shift
    if "$@" >/dev/null 2>&1; then
        PASS=$((PASS + 1))
        echo "  PASS: $desc"
    else
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  FAIL: $desc"
        echo "  FAIL: $desc"
    fi
}

assert_fail() {
    local desc="$1"
    shift
    if "$@" >/dev/null 2>&1; then
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  FAIL: $desc (expected failure but got success)"
        echo "  FAIL: $desc (expected failure but got success)"
    else
        PASS=$((PASS + 1))
        echo "  PASS: $desc"
    fi
}

assert_output_contains() {
    local desc="$1"
    local pattern="$2"
    shift 2
    local output
    output=$("$@" 2>&1) || true
    if echo "$output" | grep -q "$pattern"; then
        PASS=$((PASS + 1))
        echo "  PASS: $desc"
    else
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  FAIL: $desc (output did not contain '$pattern')"
        echo "  FAIL: $desc"
        echo "    Expected pattern: $pattern"
        echo "    Got: ${output:0:200}"
    fi
}

echo "=== agent.sh tests ==="
echo ""

# -------------------------------------------------------------------
# Syntax
# -------------------------------------------------------------------
echo "--- Syntax ---"
assert_ok "bash -n agent.sh passes" bash -n "$AGENT"

# -------------------------------------------------------------------
# Help
# -------------------------------------------------------------------
echo ""
echo "--- Help ---"
assert_output_contains "help shows usage" "USAGE" bash "$AGENT" help
assert_output_contains "help shows launch" "Launch" bash "$AGENT" help
assert_output_contains "help shows thinking" "thinking" bash "$AGENT" help
assert_output_contains "help shows context" "context" bash "$AGENT" help
assert_output_contains "help shows scrollback" "scrollback" bash "$AGENT" help
assert_output_contains "help shows profiles" "profiles" bash "$AGENT" help
assert_output_contains "--help flag works" "USAGE" bash "$AGENT" --help
assert_output_contains "-h flag works" "USAGE" bash "$AGENT" -h

# -------------------------------------------------------------------
# Subcommand help
# -------------------------------------------------------------------
echo ""
echo "--- Subcommand Help ---"
assert_output_contains "thinking help" "thinking" bash "$AGENT" thinking --help
assert_output_contains "context help" "context" bash "$AGENT" context --help
assert_output_contains "scrollback help" "scrollback" bash "$AGENT" scrollback --help
assert_output_contains "profiles help" "Manage" bash "$AGENT" profiles help

# -------------------------------------------------------------------
# Profiles
# -------------------------------------------------------------------
echo ""
echo "--- Profiles ---"

# List with no profiles dir
assert_output_contains "profiles list (no dir)" "no profiles directory" bash "$AGENT" profiles list

# Create profiles dir and test
mkdir -p "$AGENTCONTROL_PROFILES_DIR"

assert_output_contains "profiles list (empty dir)" "no profiles" bash "$AGENT" profiles list

# Create a test profile manually
cat > "$AGENTCONTROL_PROFILES_DIR/test-profile.env" << 'EOF'
ANTHROPIC_API_KEY="sk-test-123"
ANTHROPIC_BASE_URL="https://example.com"
ANTHROPIC_MODEL="test-model"
EOF

assert_output_contains "profiles list shows profile" "test-profile" bash "$AGENT" profiles list
assert_output_contains "profiles list shows vars" "ANTHROPIC_API_KEY" bash "$AGENT" profiles list

# profiles create (already exists)
assert_fail "profiles create rejects duplicate" bash "$AGENT" profiles create test-profile

# profiles create (no name)
assert_fail "profiles create requires name" bash "$AGENT" profiles create

# profiles switch (profile exists)
assert_ok "profiles switch works" bash "$AGENT" profiles switch test-profile
assert_output_contains "config updated with default" "AGENTCONTROL_DEFAULT_PROFILE" cat "$AGENTCONTROL_CONFIG"

# profiles switch (profile doesn't exist)
assert_fail "profiles switch rejects missing" bash "$AGENT" profiles switch nonexistent

# profiles unknown subcommand
assert_fail "profiles unknown fails" bash "$AGENT" profiles badcmd

# -------------------------------------------------------------------
# Thinking (server unreachable = curl will fail)
# -------------------------------------------------------------------
echo ""
echo "--- Thinking/Context (help) ---"
# Without args, these show help and exit 0
assert_ok "thinking without id shows help" bash "$AGENT" thinking
assert_ok "context without id shows help" bash "$AGENT" context
assert_output_contains "thinking help shows usage" "thinking" bash "$AGENT" thinking
assert_output_contains "context help shows usage" "context" bash "$AGENT" context

# -------------------------------------------------------------------
# List (server unreachable, falls back to screen -ls)
# -------------------------------------------------------------------
echo ""
echo "--- List (fallback) ---"
assert_output_contains "list shows error when server down" "unreachable\|screen" bash "$AGENT" list

# -------------------------------------------------------------------
# Summary
# -------------------------------------------------------------------
echo ""
echo "==================================="
echo "Results: $PASS passed, $FAIL failed"
echo "==================================="

if [[ $FAIL -gt 0 ]]; then
    echo ""
    echo "Failures:"
    echo -e "$ERRORS"
    exit 1
fi
