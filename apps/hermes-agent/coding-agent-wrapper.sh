#!/bin/bash
# ─────────────────────────────────────────────────────────────────────
# Launcher for the coding-agent CLIs: Claude Code (`claude`) and the
# Antigravity CLI (`agy`). /usr/local/bin/{claude,agy} symlink here.
#
# Hermes and the terminals run as root. The CLIs never do: they run as the
# unprivileged `coder` user with a scrubbed environment, so they cannot read
# the Supervisor token, App options, Hermes profile secrets or backups, and
# can only write inside `coding_agent_dirs` (granted by ACL at App start).
#
# Credentials: interactive logins live in $AGENT_HOME. Environment
# credentials come only from `env_vars` entries named CODING_AGENT_<NAME>,
# passed on as <NAME> (e.g. CODING_AGENT_CLAUDE_CODE_OAUTH_TOKEN).
# ─────────────────────────────────────────────────────────────────────
set -euo pipefail

AGENT_USER=coder
AGENT_HOME=/config/.coding-agents
OPTIONS_FILE=/data/options.json
DIRS_FILE=/etc/hermes-coding-agent-dirs

tool="$(basename "$0")"
real="$AGENT_HOME/.local/bin/$tool"

if [ "$(id -un)" = "$AGENT_USER" ]; then
    exec "$real" "$@"
fi
if [ "$(id -u)" != 0 ]; then
    echo "$tool: must be started by root or $AGENT_USER" >&2
    exit 1
fi
if [ ! -x "$real" ]; then
    echo "$tool is not installed. Enable it in the Hermes Agent App options and restart the App." >&2
    exit 127
fi

as_agent() {
    setpriv --reuid="$AGENT_USER" --regid="$AGENT_USER" --clear-groups --no-new-privs "$@"
}

if ! as_agent /bin/sh -c 'cd "$1"' sh "$PWD" 2>/dev/null; then
    echo "$tool: $PWD is not accessible to coding agents." >&2
    echo "Run it from one of the coding_agent_dirs:" >&2
    sed 's/^/  /' "$DIRS_FILE" >&2 2>/dev/null || true
    exit 1
fi

env_args=(
    "HOME=$AGENT_HOME"
    "USER=$AGENT_USER"
    "LOGNAME=$AGENT_USER"
    "SHELL=/bin/bash"
    "PATH=$AGENT_HOME/.local/bin:/usr/local/go/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    "LANG=${LANG:-C.UTF-8}"
)
for name in TERM COLORTERM TZ COLUMNS LINES NO_COLOR FORCE_COLOR LC_ALL LC_CTYPE; do
    if [ -n "${!name:-}" ]; then
        env_args+=("$name=${!name}")
    fi
done
if [ -r "$OPTIONS_FILE" ]; then
    while IFS= read -r -d '' pair; do
        env_args+=("${pair#CODING_AGENT_}")
    done < <(jq -j '.env_vars // [] | .[]
        | select(.name | test("^CODING_AGENT_[A-Z_][A-Z0-9_]*$"))
        | select((.value // "") != "")
        | "\(.name)=\(.value)\u0000"' "$OPTIONS_FILE")
fi

exec setpriv --reuid="$AGENT_USER" --regid="$AGENT_USER" --clear-groups --no-new-privs \
    env -i "${env_args[@]}" "$real" "$@"
