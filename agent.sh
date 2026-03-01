#!/bin/bash
# agent - Remote Claude Code session manager
#
# Launches interactive Claude Code sessions in persistent screen sessions.
# Sessions survive SSH disconnects and can be reattached.

set -euo pipefail

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Source user config if it exists (keeps personal settings out of the repo)
AGENTCONTROL_CONFIG="${AGENTCONTROL_CONFIG:-$HOME/.agentcontrol/config}"
[[ -f "$AGENTCONTROL_CONFIG" ]] && source "$AGENTCONTROL_CONFIG"

# Defaults (overridden by config file or environment variables)
AGENTCONTROL_HOST="${AGENTCONTROL_HOST:-localhost}"
AGENTCONTROL_PORT="${AGENTCONTROL_PORT:-8888}"
API="http://${AGENTCONTROL_HOST}:${AGENTCONTROL_PORT}"

# SSH target for interactive sessions. Set to "" for local mode.
AGENTCONTROL_REMOTE="${AGENTCONTROL_REMOTE:-}"

# Default profile for provider/account switching
AGENTCONTROL_DEFAULT_PROFILE="${AGENTCONTROL_DEFAULT_PROFILE:-}"

# Profiles directory
AGENTCONTROL_PROFILES_DIR="${AGENTCONTROL_PROFILES_DIR:-$HOME/.agentcontrol/profiles}"

# ---------------------------------------------------------------------------
# Help
# ---------------------------------------------------------------------------

usage() {
    cat <<'EOF'
agent - Remote Claude Code session manager

Launches interactive Claude Code sessions in persistent screen sessions.
Sessions survive SSH disconnects. A web dashboard is available at
http://<AGENTCONTROL_HOST>:<AGENTCONTROL_PORT>.

USAGE
    agent [options] [directory] [-- claude_args...]     Launch a new session
    agent attach <id>                                   Reattach to a session
    agent list [--status running|finished|killed] [--since <hours>]
    agent kill <id>
    agent show <id>
    agent logs <id>
    agent thinking <id>                                 Show thinking/reasoning
    agent context <id>                                  Show portable context
    agent scrollback <id> [lines]                       Dump scrollback buffer
    agent profiles [create|switch|list]                 Manage profiles

LAUNCHING
    The default action is to launch an interactive Claude Code session.
    The directory is a path on the server (absolute, or use ~ for remote home).

    agent ~/dev/myproject                     # launch in a project dir
    agent ~/dev/myproject --model sonnet      # with claude flags
    agent                                     # launch in remote $HOME
    agent --desc "Fix login" ~/dev/webapp     # with a dashboard label

    After launching, you're in a live Claude Code terminal. To detach without
    stopping the session, press Ctrl+A then D. To reattach later:

    agent attach <id>

REATTACHING
    agent attach <id>

    Reconnects to a running session after SSH disconnect or detach.
    Find session IDs with "agent list --status running".

SETUP
    1. Copy agent.sh to your PATH:
         cp agent.sh /usr/local/bin/agent && chmod +x /usr/local/bin/agent

    2. Create ~/.agentcontrol/config with your settings (see config.example).

    3. Ensure the server is running on the target machine:
         python3 server.py &

    4. Ensure SSH key auth is set up for remote mode:
         ssh-copy-id <user>@<host>

ENVIRONMENT
    AGENTCONTROL_CONFIG   Config file path    (default: ~/.agentcontrol/config)
    AGENTCONTROL_HOST     API hostname        (default: localhost)
    AGENTCONTROL_PORT     API port            (default: 8888)
    AGENTCONTROL_REMOTE   SSH target          (default: "" = local mode)
                          Set to "user@host" for remote mode.

EXAMPLES
    agent ~/dev/api                           # start session
    agent ~/dev/api --model sonnet            # with specific model
    agent --desc "Bug fix" ~/dev/app          # labeled for dashboard
    agent attach a1b2c3d4e5f6                 # reattach after disconnect
    agent list --status running               # see active sessions
    agent kill a1b2c3d4e5f6                   # stop a session
EOF
    exit 0
}

help_launch() {
    cat <<'EOF'
agent [options] [directory] [-- claude_args...]

Launch an interactive Claude Code session on the server.

ARGUMENTS
    directory       Working directory on the server. Use absolute paths or ~
                    for the remote home directory. Defaults to ~ if omitted.

OPTIONS
    --desc TEXT             Short label shown in the web dashboard.
    --profile NAME          Use a named profile (provider/account).
    --continue-from ID      Continue from a previous session's context.
    --                      Everything after this is passed to the claude CLI.

    Any flags not recognized by agent are passed through to claude
    (e.g., --model, --allowedTools).

EXAMPLES
    agent ~/dev/myproject
    agent --desc "Auth refactor" ~/dev/api --model sonnet
    agent --profile openrouter ~/dev/api     # use specific profile
    agent --continue-from abc123 ~/dev/proj  # continue previous work
    agent ~/dev/api -- --allowedTools "Bash(read_only:true),Read,Glob,Grep"
    agent                                    # launches in remote ~/

NOTES
    - In remote mode, paths are on the server, not your local machine.
    - Use ~ for the remote user's home (not your local ~).
      To prevent local expansion: agent '~/dev/proj'
    - Detach with Ctrl+A, D. Reattach with: agent attach <id>
EOF
    exit 0
}

help_attach() {
    cat <<'EOF'
agent attach <id>

Reattach to a running Claude Code session.

Use this after:
  - Your SSH connection dropped
  - You detached with Ctrl+A, D
  - You closed your terminal

Find running session IDs with:
  agent list --status running

EXAMPLE
    agent attach a1b2c3d4e5f6
EOF
    exit 0
}

help_list() {
    cat <<'EOF'
agent list [options]

List agent sessions.

OPTIONS
    --status <running|finished|killed>    Filter by status
    --since <hours>                       Only show agents from last N hours

EXAMPLES
    agent list                            # all agents
    agent list --status running           # active sessions only
    agent list --since 24                 # last 24 hours
EOF
    exit 0
}

help_kill() {
    cat <<'EOF'
agent kill <id>

Kill a running session. The session is terminated and marked as "killed"
in the dashboard. Find IDs with: agent list --status running
EOF
    exit 0
}

help_show() {
    cat <<'EOF'
agent show <id>

Show session metadata: description, directory, status, timestamps,
screen session name, and PID.
EOF
    exit 0
}

help_logs() {
    cat <<'EOF'
agent logs <id>

Show captured output for headless agents (launched via the web dashboard).
For interactive sessions, reattach instead: agent attach <id>
EOF
    exit 0
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

is_path() {
    [[ "$1" == /* || "$1" == '~'* || "$1" == .* ]]
}

# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

cmd_launch() {
    local dir=""
    local desc=""
    local profile=""
    local continue_from=""
    local claude_args=()
    local past_separator=false

    while [[ $# -gt 0 ]]; do
        if $past_separator; then
            claude_args+=("$1"); shift; continue
        fi
        case "$1" in
            --desc|--description)
                desc="$2"; shift 2 ;;
            --profile)
                profile="$2"; shift 2 ;;
            --continue-from)
                continue_from="$2"; shift 2 ;;
            --help|-h)
                help_launch ;;
            --)
                past_separator=true; shift ;;
            -*)
                # Flags pass through to claude
                claude_args+=("$1"); shift ;;
            *)
                if [[ -z "$dir" ]] && is_path "$1"; then
                    dir="$1"; shift
                else
                    # Positional args after directory go to claude
                    claude_args+=("$1"); shift
                fi
                ;;
        esac
    done

    # Use default profile if none specified
    [[ -z "$profile" && -n "$AGENTCONTROL_DEFAULT_PROFILE" ]] && profile="$AGENTCONTROL_DEFAULT_PROFILE"

    # Source profile if specified
    if [[ -n "$profile" ]]; then
        local profile_file="${AGENTCONTROL_PROFILES_DIR}/${profile}.env"
        if [[ -f "$profile_file" ]]; then
            echo "Profile: $profile"
            set -a
            source "$profile_file"
            set +a
        else
            echo "Error: profile not found: $profile_file" >&2
            echo "Available profiles: $(ls "${AGENTCONTROL_PROFILES_DIR}"/*.env 2>/dev/null | xargs -I{} basename {} .env | tr '\n' ' ')" >&2
            exit 1
        fi
    fi

    # Handle --continue-from: load context from previous session
    if [[ -n "$continue_from" ]]; then
        local context_file="$HOME/.agentcontrol/sessions/${continue_from}/context.md"
        if [[ -f "$context_file" ]]; then
            echo "Continuing from session: $continue_from"
            # Prepend context to claude args as initial prompt via -p
            local prev_context
            prev_context=$(cat "$context_file")
            claude_args=("-p" "Continue from previous session. Here is the context:

${prev_context}

Continue the work described above." "${claude_args[@]}")
        else
            echo "Warning: no context.md found for session $continue_from" >&2
            echo "Generating context from server..." >&2
            local ctx
            ctx=$(curl -s "${API}/api/agents/${continue_from}/context" | python3 -c "
import json, sys
data = json.load(sys.stdin)
print(data.get('context', ''))
" 2>/dev/null) || true
            if [[ -n "$ctx" ]]; then
                claude_args=("-p" "Continue from previous session. Here is the context:

${ctx}

Continue the work described above." "${claude_args[@]}")
            else
                echo "Warning: could not load context for $continue_from" >&2
            fi
        fi
    fi

    # In remote mode, translate local paths to remote-appropriate paths
    if [[ -n "$AGENTCONTROL_REMOTE" && -n "$dir" ]]; then
        # Detect shell-expanded ~ (caller's shell substituted local HOME)
        if [[ "$dir" == "$HOME/"* ]]; then
            dir="~/${dir#$HOME/}"
        elif [[ "$dir" == "$HOME" ]]; then
            dir="~"
        fi
        # Relative ./ paths resolve against remote HOME; normalize for clarity
        if [[ "$dir" == ./* ]]; then
            dir="~/${dir#./}"
        elif [[ "$dir" == "." ]]; then
            dir="~"
        fi
    fi

    # Default directory to remote home
    [[ -z "$dir" ]] && dir='~'

    # Normalize ~ to $HOME for shell expansion on remote
    local remote_dir="$dir"
    if [[ "$remote_dir" == '~' ]]; then
        remote_dir='$HOME'
    elif [[ "$remote_dir" == '~/'* ]]; then
        remote_dir='$HOME/'"${remote_dir#\~/}"
    fi

    # Default description
    [[ -z "$desc" ]] && desc="Session in $dir"

    # Register with server
    local payload
    payload=$(python3 -c "
import json, sys
print(json.dumps({
    'directory': sys.argv[1],
    'description': sys.argv[2],
    'extra_args': sys.argv[3],
    'mode': 'interactive'
}))
" "$dir" "$desc" "${claude_args[*]:-}")

    local result agent_id
    result=$(curl -s --max-time 5 -X POST "$API/api/agents" \
        -H "Content-Type: application/json" \
        -d "$payload" 2>/dev/null) || true

    agent_id=$(echo "$result" | python3 -c "
import json, sys
try:
    print(json.load(sys.stdin).get('agent',{}).get('id',''))
except: print('')
" 2>/dev/null) || true

    if [[ -z "$agent_id" ]]; then
        agent_id=$(python3 -c "import uuid; print(uuid.uuid4().hex[:12])")
        echo "Warning: server unreachable, using local ID: $agent_id" >&2
    fi

    local screen_name="agent-${agent_id}"

    echo "Session: $agent_id"
    echo "Screen:  $screen_name"
    echo "Dir:     $dir"
    [[ ${#claude_args[@]} -gt 0 ]] && echo "Args:    ${claude_args[*]}"
    echo ""
    echo "Detach: Ctrl+A, D"
    echo "Reattach: agent attach $agent_id"
    echo "---"

    # Build safely-escaped claude args for remote shell
    local escaped_args=""
    if [[ ${#claude_args[@]} -gt 0 ]]; then
        escaped_args=$(python3 -c "
import shlex, sys
print(' '.join(shlex.quote(a) for a in sys.argv[1:]))
" "${claude_args[@]}")
    fi

    # Set up session directory and screen logging
    local session_dir="$HOME/.agentcontrol/sessions/${agent_id}"
    mkdir -p "$session_dir"
    local screen_log="${session_dir}/screen.log"

    if [[ -n "$AGENTCONTROL_REMOTE" ]]; then
        local remote_session_dir="\$HOME/.agentcontrol/sessions/${agent_id}"
        local remote_screen_log="${remote_session_dir}/screen.log"
        local remote_script="
mkdir -p \"$remote_session_dir\"
if [ ! -d \"$remote_dir\" ]; then
    echo \"Directory does not exist on remote: $dir\"
    printf 'Create it? [y/N] '
    read answer
    case \"\$answer\" in
        [yY]*) mkdir -p \"$remote_dir\" && echo Created. ;;
        *) echo Aborting.; exit 1 ;;
    esac
fi
cd \"$remote_dir\" || { echo \"Error: cannot cd to $dir\"; exit 1; }
unset CLAUDECODE
export PATH=\"\$HOME/.local/bin:\$PATH\"
screen -h 50000 -L -Logfile \"$remote_screen_log\" -S $screen_name claude $escaped_args"
        ssh -t "$AGENTCONTROL_REMOTE" "$remote_script"
    else
        local expanded_dir="${dir/#\~/$HOME}"
        if [[ ! -d "$expanded_dir" ]]; then
            read -rp "Directory $dir does not exist. Create it? [y/N] " answer
            if [[ "$answer" == [yY]* ]]; then
                mkdir -p "$expanded_dir"
                echo "Created $dir."
            else
                echo "Aborting." >&2
                exit 1
            fi
        fi
        cd "$expanded_dir" && unset CLAUDECODE && screen -h 50000 -L -Logfile "$screen_log" -S "$screen_name" claude "${claude_args[@]}"
    fi

    echo ""
    echo "Session $agent_id detached or finished."
    echo "Reattach: agent attach $agent_id"
}

cmd_attach() {
    if [[ $# -lt 1 || "$1" == "--help" || "$1" == "-h" ]]; then
        help_attach
    fi

    local agent_id="$1"
    local screen_name="agent-${agent_id}"

    echo "Reattaching to $agent_id..."

    if [[ -n "$AGENTCONTROL_REMOTE" ]]; then
        ssh -t "$AGENTCONTROL_REMOTE" "screen -d -r $screen_name" || {
            echo ""
            echo "Could not attach to session $agent_id."
            echo "It may have finished. Check: agent list --status running"
            exit 1
        }
    else
        screen -d -r "$screen_name" || {
            echo ""
            echo "Could not attach to session $agent_id."
            echo "It may have finished. Check: agent list --status running"
            exit 1
        }
    fi
}

cmd_list() {
    local status=""
    local since=""

    while [[ $# -gt 0 ]]; do
        case "$1" in
            --status) status="$2"; shift 2 ;;
            --since)  since="$2"; shift 2 ;;
            -h|--help) help_list ;;
            *) shift ;;
        esac
    done

    local url="${API}/api/agents?"
    [[ -n "$status" ]] && url="${url}status=${status}&"
    [[ -n "$since" ]]  && url="${url}since=${since}&"

    local response
    response=$(curl -s --max-time 5 "$url" 2>/dev/null) || true

    if [[ -z "$response" ]]; then
        echo "Error: server unreachable at $API" >&2
        echo "Start the agentcontrol server and try again." >&2

        # Fall back to listing screen sessions via SSH
        echo ""
        echo "Active screen sessions:"
        if [[ -n "$AGENTCONTROL_REMOTE" ]]; then
            ssh -o ConnectTimeout=5 "$AGENTCONTROL_REMOTE" "screen -ls" 2>/dev/null || echo "(could not reach remote)"
        else
            screen -ls 2>/dev/null || echo "(none)"
        fi
        exit 1
    fi

    echo "$response" | python3 -c "
import json, sys

data = json.load(sys.stdin)
agents = data.get('agents', [])

if not agents:
    print('No agents found.')
    sys.exit(0)

print(f\"{'ID':<14} {'Status':<10} {'Description':<35} {'Directory':<30} {'Started'}\")
print('-' * 120)

for a in agents:
    desc = a.get('description') or a.get('prompt','')[:35]
    if len(desc) > 35: desc = desc[:32] + '...'
    d = a.get('directory','')
    if len(d) > 30: d = '...' + d[-27:]
    started = a.get('start_time','')[:19].replace('T',' ')
    print(f\"{a['id']:<14} {a['status']:<10} {desc:<35} {d:<30} {started}\")

print(f\"\n{len(agents)} agent(s)\")
"
}

cmd_kill() {
    if [[ $# -lt 1 || "$1" == "--help" || "$1" == "-h" ]]; then
        help_kill
    fi

    curl -s -X POST "${API}/api/agents/$1/kill" | python3 -c "
import json, sys
d = json.load(sys.stdin)
print(d.get('message', json.dumps(d)))
"
}

cmd_show() {
    if [[ $# -lt 1 || "$1" == "--help" || "$1" == "-h" ]]; then
        help_show
    fi

    curl -s "${API}/api/agents/$1" | python3 -c "
import json, sys
a = json.load(sys.stdin)
if 'error' in a:
    print(f\"Error: {a['error']}\")
    sys.exit(1)
print(f\"Agent: {a['id']}\")
print(f\"  Description: {a.get('description','')}\")
print(f\"  Directory:   {a.get('directory','')}\")
print(f\"  Status:      {a.get('status','')}\")
print(f\"  Started:     {a.get('start_time','')}\")
print(f\"  Ended:       {a.get('end_time','') or '-'}\")
print(f\"  Screen:      {a.get('screen_name','')}\")
print(f\"  PID:         {a.get('pid','')}\")
print(f\"  Extra args:  {a.get('extra_args','')}\")
"
}

cmd_logs() {
    if [[ $# -lt 1 || "$1" == "--help" || "$1" == "-h" ]]; then
        help_logs
    fi

    curl -s "${API}/api/agents/$1" | python3 -c "
import json, sys
a = json.load(sys.stdin)
if 'error' in a:
    print(f\"Error: {a['error']}\")
    sys.exit(1)
log = a.get('log', '')
if not log:
    print('(no log output yet)')
    print('For interactive sessions, use: agent attach ${a[\"id\"]}')
    sys.exit(0)

for line in log.split('\n'):
    if not line.strip(): continue
    try:
        obj = json.loads(line)
        t = obj.get('type','')
        if t == 'assistant' and obj.get('message',{}).get('content'):
            for block in obj['message']['content']:
                if block.get('type') == 'text':
                    print(block['text'])
                elif block.get('type') == 'tool_use':
                    print(f\"[Tool: {block.get('name','')}]\")
        elif t == 'result':
            if obj.get('result'):
                print(f\"\n--- Result ---\n{obj['result']}\")
        elif t == 'error':
            print(f\"[ERROR] {obj.get('error',{}).get('message', json.dumps(obj))}\")
        elif t != 'system':
            print(line)
    except json.JSONDecodeError:
        print(line)
"
}

cmd_thinking() {
    if [[ $# -lt 1 || "$1" == "--help" || "$1" == "-h" ]]; then
        echo "agent thinking <id>"
        echo ""
        echo "Show captured thinking/reasoning blocks from a session."
        echo "Thinking is extracted from stream-json output of headless agents."
        exit 0
    fi

    curl -s "${API}/api/agents/$1/thinking" | python3 -c "
import json, sys
data = json.load(sys.stdin)
entries = data.get('thinking', [])
if not entries:
    print('No thinking blocks captured for this session.')
    print('Thinking is only available for headless agents with stream-json output.')
    sys.exit(0)
for i, entry in enumerate(entries, 1):
    print(f'--- Thinking Block {i} ---')
    print(entry.get('thinking', ''))
    print()
print(f'{len(entries)} thinking block(s)')
"
}

cmd_context() {
    if [[ $# -lt 1 || "$1" == "--help" || "$1" == "-h" ]]; then
        echo "agent context <id>"
        echo ""
        echo "Show or generate the portable context summary for a session."
        echo "The context.md file is a human-readable, provider-agnostic summary"
        echo "that can be fed to any model to continue the work."
        exit 0
    fi

    curl -s "${API}/api/agents/$1/context" | python3 -c "
import json, sys
data = json.load(sys.stdin)
context = data.get('context', '')
if not context:
    print('No context available for this session yet.')
    print('Context is generated when a headless agent finishes.')
    sys.exit(0)
print(context)
"
}

cmd_profiles() {
    local subcmd="${1:-list}"
    shift 2>/dev/null || true

    case "$subcmd" in
        list|ls)
            echo "Profiles directory: $AGENTCONTROL_PROFILES_DIR"
            echo ""
            if [[ ! -d "$AGENTCONTROL_PROFILES_DIR" ]]; then
                echo "(no profiles directory found)"
                echo "Create one with: agent profiles create <name>"
                exit 0
            fi
            local count=0
            local default_marker=""
            for f in "$AGENTCONTROL_PROFILES_DIR"/*.env; do
                [[ -f "$f" ]] || continue
                local name
                name=$(basename "$f" .env)
                default_marker=""
                [[ "$name" == "$AGENTCONTROL_DEFAULT_PROFILE" ]] && default_marker=" (default)"
                echo "  $name$default_marker"
                # Show key vars from profile
                grep -E '^(ANTHROPIC_|CLAUDE_CONFIG_DIR|ANTHROPIC_MODEL)' "$f" 2>/dev/null | sed 's/^/    /' || true
                count=$((count + 1))
            done
            if [[ $count -eq 0 ]]; then
                echo "(no profiles found)"
                echo "Create one with: agent profiles create <name>"
            else
                echo ""
                echo "$count profile(s)"
            fi
            ;;

        create)
            local name="${1:-}"
            if [[ -z "$name" ]]; then
                echo "Usage: agent profiles create <name>"
                exit 1
            fi
            mkdir -p "$AGENTCONTROL_PROFILES_DIR"
            local profile_file="${AGENTCONTROL_PROFILES_DIR}/${name}.env"
            if [[ -f "$profile_file" ]]; then
                echo "Profile '$name' already exists at: $profile_file"
                exit 1
            fi

            echo "Creating profile: $name"
            echo ""
            echo "Select profile type:"
            echo "  1) Claude Max (separate OAuth account)"
            echo "  2) API key (Anthropic, OpenRouter, or LiteLLM proxy)"
            echo ""
            read -rp "Choice [1-2]: " choice

            case "$choice" in
                1)
                    cat > "$profile_file" <<ENVEOF
# Profile: $name (Claude Max account)
# Run: CLAUDE_CONFIG_DIR=\$HOME/.claude-profiles/$name claude auth login
CLAUDE_CONFIG_DIR="\$HOME/.claude-profiles/$name"
ENVEOF
                    echo ""
                    echo "Profile created: $profile_file"
                    echo ""
                    echo "Next: authenticate this profile:"
                    echo "  CLAUDE_CONFIG_DIR=\$HOME/.claude-profiles/$name claude auth login"
                    ;;
                2)
                    read -rp "API key: " api_key
                    read -rp "Base URL (enter for default, or e.g. https://openrouter.ai/api/v1): " base_url
                    read -rp "Model (enter for default, or e.g. openai/gpt-4o): " model
                    {
                        echo "# Profile: $name (API key)"
                        echo "ANTHROPIC_API_KEY=\"$api_key\""
                        [[ -n "$base_url" ]] && echo "ANTHROPIC_BASE_URL=\"$base_url\""
                        [[ -n "$model" ]] && echo "ANTHROPIC_MODEL=\"$model\""
                    } > "$profile_file"
                    echo ""
                    echo "Profile created: $profile_file"
                    ;;
                *)
                    echo "Invalid choice." >&2
                    exit 1
                    ;;
            esac
            ;;

        switch)
            local name="${1:-}"
            if [[ -z "$name" ]]; then
                echo "Usage: agent profiles switch <name>"
                exit 1
            fi
            local profile_file="${AGENTCONTROL_PROFILES_DIR}/${name}.env"
            if [[ ! -f "$profile_file" ]]; then
                echo "Profile not found: $name" >&2
                exit 1
            fi
            # Update config file with default profile
            local config_file="${AGENTCONTROL_CONFIG:-$HOME/.agentcontrol/config}"
            if grep -q 'AGENTCONTROL_DEFAULT_PROFILE' "$config_file" 2>/dev/null; then
                sed -i.bak "s|^AGENTCONTROL_DEFAULT_PROFILE=.*|AGENTCONTROL_DEFAULT_PROFILE=\"$name\"|" "$config_file"
                rm -f "${config_file}.bak"
            else
                echo "" >> "$config_file"
                echo "AGENTCONTROL_DEFAULT_PROFILE=\"$name\"" >> "$config_file"
            fi
            echo "Default profile set to: $name"
            echo "All new sessions will use this profile unless overridden with --profile."
            ;;

        -h|--help|help)
            echo "agent profiles [subcommand]"
            echo ""
            echo "Manage provider/account profiles."
            echo ""
            echo "SUBCOMMANDS"
            echo "    list              List all profiles (default)"
            echo "    create <name>     Create a new profile interactively"
            echo "    switch <name>     Set the default profile"
            echo ""
            echo "USAGE"
            echo "    agent --profile <name> ~/dev/proj    Launch with specific profile"
            echo "    agent profiles create my-account     Create a new profile"
            echo "    agent profiles switch my-account     Set as default"
            echo ""
            echo "Profiles are stored in: $AGENTCONTROL_PROFILES_DIR/<name>.env"
            ;;

        *)
            echo "Unknown profiles subcommand: $subcmd" >&2
            echo "Run: agent profiles help" >&2
            exit 1
            ;;
    esac
}

cmd_scrollback() {
    if [[ $# -lt 1 || "$1" == "--help" || "$1" == "-h" ]]; then
        echo "agent scrollback <id> [lines]"
        echo ""
        echo "Dump the scrollback buffer of a running screen session."
        echo "Default: last 200 lines. Use 'all' for the full buffer."
        echo ""
        echo "Alternatives for viewing session output:"
        echo "  - Screen scroll mode: Ctrl+A, [ (then use arrow keys/PgUp)"
        echo "  - Tail screen log:    tail -f ~/.agentcontrol/sessions/<id>/screen.log"
        exit 0
    fi

    local agent_id="$1"
    local lines="${2:-200}"
    local screen_name="agent-${agent_id}"
    local tmpfile="/tmp/agentcontrol-scrollback-${agent_id}"

    # Try screen hardcopy first
    if [[ -n "$AGENTCONTROL_REMOTE" ]]; then
        ssh "$AGENTCONTROL_REMOTE" "screen -S $screen_name -X hardcopy -h $tmpfile && cat $tmpfile && rm -f $tmpfile" 2>/dev/null
    else
        screen -S "$screen_name" -X hardcopy -h "$tmpfile" 2>/dev/null
        if [[ -f "$tmpfile" ]]; then
            if [[ "$lines" == "all" ]]; then
                cat "$tmpfile"
            else
                tail -n "$lines" "$tmpfile"
            fi
            rm -f "$tmpfile"
        else
            # Fall back to session screen log
            local logfile="$HOME/.agentcontrol/sessions/${agent_id}/screen.log"
            if [[ -f "$logfile" ]]; then
                if [[ "$lines" == "all" ]]; then
                    cat "$logfile"
                else
                    tail -n "$lines" "$logfile"
                fi
            else
                echo "No scrollback available. Session may not be running." >&2
                exit 1
            fi
        fi
    fi
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

# No args = launch in default directory
if [[ $# -eq 0 ]]; then
    cmd_launch
    exit 0
fi

# Check if first arg is a subcommand
case "$1" in
    attach)     shift; cmd_attach "$@" ;;
    list)       shift; cmd_list "$@" ;;
    kill)       shift; cmd_kill "$@" ;;
    show)       shift; cmd_show "$@" ;;
    logs)       shift; cmd_logs "$@" ;;
    thinking)   shift; cmd_thinking "$@" ;;
    context)    shift; cmd_context "$@" ;;
    scrollback) shift; cmd_scrollback "$@" ;;
    profiles)   shift; cmd_profiles "$@" ;;
    help|--help|-h) usage ;;
    *)
        # Not a subcommand — this is a launch
        cmd_launch "$@"
        ;;
esac
