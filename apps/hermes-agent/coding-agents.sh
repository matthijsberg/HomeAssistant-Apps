#!/bin/bash
# shellcheck shell=bash
# ─────────────────────────────────────────────────────────────────────
# Coding-agent CLIs (Claude Code, Antigravity) — sourced by run.sh.
#
# Opt-in via enable_claude_code / enable_antigravity. The CLIs are installed
# with their official, checksum-verifying installers into the persistent
# home of the unprivileged `coder` user and keep themselves up to date.
# /usr/local/bin/{claude,agy} drop to that user (coding-agent-wrapper.sh).
#
# Access model for `coder`:
#   * read/write (ACL, inherited by new files) on every coding_agent_dirs entry
#   * traverse-only (--x) on each ancestor of those directories
#   * no access (---) to every other entry beside those ancestors in /config,
#     /share and /media, and to /backup and /data entirely (symlinks are left
#     alone; /ssl is read-only and holds only the 0600 key and public certs)
#
# This keeps the CLIs away from secrets and limits what they can change. It
# is not a full sandbox: the dashboard on 127.0.0.1 and code that Hermes
# (root) later runs from a workspace are still paths back to root.
#
# Consumes: ENABLE_CLAUDE_CODE  ENABLE_ANTIGRAVITY  CODING_AGENT_DIRS[]  log()
# ─────────────────────────────────────────────────────────────────────

CODING_AGENT_USER=coder
CODING_AGENT_HOME=/config/.coding-agents
CODING_AGENT_DIRS_FILE=/etc/hermes-coding-agent-dirs
CODING_AGENT_ROOTS=(/config /share /media)
CODING_AGENT_CLAUDE_INSTALLER="https://claude.ai/install.sh"
CODING_AGENT_AGY_INSTALLER="https://antigravity.google/cli/install.sh"

coding_agents_enabled() {
    [ "${ENABLE_CLAUDE_CODE:-false}" = "true" ] || [ "${ENABLE_ANTIGRAVITY:-false}" = "true" ]
}

_coding_agent_as_user() {
    setpriv --reuid="$CODING_AGENT_USER" --regid="$CODING_AGENT_USER" --clear-groups --no-new-privs \
        env -i HOME="$CODING_AGENT_HOME" USER="$CODING_AGENT_USER" LOGNAME="$CODING_AGENT_USER" \
        LANG="${LANG:-C.UTF-8}" SHELL=/bin/bash \
        PATH="$CODING_AGENT_HOME/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
        "$@"
}

# Print the normalized directory, or nothing when it is not allowed: it must
# be below /config, /share or /media, and not inside a hidden top-level entry
# (/config/.hermes, /config/.coding-agents, …) where secrets and state live.
_coding_agent_normalize_dir() {
    local dir root rel
    dir="$(realpath -m -- "$1" 2>/dev/null)" || return 0
    for root in "${CODING_AGENT_ROOTS[@]}"; do
        case "$dir" in
            "$root"/?*)
                rel="${dir#"$root"/}"
                case "$rel" in .*) return 0 ;; esac
                printf '%s\n' "$dir"
                return 0
                ;;
        esac
    done
}

# Grant `coder` traverse on each ancestor of the allowed dirs and remove its
# access to every sibling entry that is neither allowed nor an ancestor.
_coding_agent_lock_down() {
    local -a allowed=("$@")
    local -A keep=()
    local d parent entry root
    local -a deny=() traverse=()

    for d in "${allowed[@]}"; do
        keep["$d"]=1
        parent="$d"
        while [ "$parent" != "/" ]; do
            parent="$(dirname "$parent")"
            keep["$parent"]=1
        done
    done
    keep["$CODING_AGENT_HOME"]=1

    for d in "${!keep[@]}"; do
        # Ancestors only; the allowed dirs themselves get rwX below.
        [ "$d" = "/" ] && continue
        local is_allowed=0 a
        for a in "${allowed[@]}" "$CODING_AGENT_HOME"; do
            [ "$a" = "$d" ] && is_allowed=1
        done
        [ "$is_allowed" = 1 ] && continue
        traverse+=("$d")
        shopt -s nullglob dotglob
        for entry in "$d"/*; do
            # setfacl would follow a symlink and could close an allowed dir.
            [ -L "$entry" ] && continue
            [ -n "${keep[$entry]:-}" ] || deny+=("$entry")
        done
        shopt -u nullglob dotglob
    done

    # Mapped roots without any allowed dir are closed entirely.
    for root in "${CODING_AGENT_ROOTS[@]}" /backup /data; do
        [ -d "$root" ] && [ -z "${keep[$root]:-}" ] && deny+=("$root")
    done

    if [ "${#traverse[@]}" -gt 0 ]; then
        setfacl -m "u:${CODING_AGENT_USER}:--x" "${traverse[@]}" 2>/dev/null || true
    fi
    if [ "${#deny[@]}" -gt 0 ]; then
        setfacl -m "u:${CODING_AGENT_USER}:---" "${deny[@]}" 2>/dev/null || true
    fi
    return 0
}

coding_agents_apply_access() {
    local -a allowed=()
    local raw d
    for raw in "${CODING_AGENT_DIRS[@]}"; do
        d="$(_coding_agent_normalize_dir "$raw")"
        if [ -z "$d" ]; then
            log "[coding-agents] WARNING: ignoring coding_agent_dirs entry '$raw' (must be below /config, /share or /media and not in a hidden directory)"
            continue
        fi
        mkdir -p "$d" || continue
        allowed+=("$d")
    done

    printf '%s\n' "${allowed[@]}" > "$CODING_AGENT_DIRS_FILE"
    chmod 0644 "$CODING_AGENT_DIRS_FILE"

    for d in "${allowed[@]}"; do
        setfacl -R -P -m "u:${CODING_AGENT_USER}:rwX,d:u:${CODING_AGENT_USER}:rwX" "$d" 2>/dev/null \
            || log "[coding-agents] WARNING: could not grant access to $d (filesystem without ACL support?)"
        log "[coding-agents] Workspace: $d"
    done
    _coding_agent_lock_down "${allowed[@]}"
}

_coding_agent_install() {
    local label="$1" bin="$2" url="$3"
    if [ -x "$CODING_AGENT_HOME/.local/bin/$bin" ]; then
        log "[coding-agents] $label: $("/usr/local/bin/$bin" --version 2>/dev/null | head -n1 || echo installed) (self-updating)"
        return 0
    fi
    log "[coding-agents] Installing $label (latest) ..."
    local script
    script="$(mktemp)"
    chmod 0644 "$script"
    if curl -fsSL "$url" -o "$script" \
        && (cd "$CODING_AGENT_HOME" && _coding_agent_as_user /bin/bash "$script") >/dev/null 2>&1 \
        && [ -x "$CODING_AGENT_HOME/.local/bin/$bin" ]; then
        log "[coding-agents] $label installed: $("/usr/local/bin/$bin" --version 2>/dev/null | head -n1)"
    else
        log "[coding-agents] WARNING: $label installation failed; it will be retried on the next App start"
    fi
    rm -f "$script"
}

coding_agents_setup() {
    if ! coding_agents_enabled; then
        return 0
    fi
    install -d -m 0700 -o "$CODING_AGENT_USER" -g "$CODING_AGENT_USER" "$CODING_AGENT_HOME"

    # Repositories in the workspace are owned by root; let `coder` use them.
    # Never set this for root: root must keep refusing coder-owned repositories.
    if ! grep -qs 'directory = \*' "$CODING_AGENT_HOME/.gitconfig"; then
        _coding_agent_as_user git config --global --add safe.directory '*' || true
    fi

    coding_agents_apply_access

    if [ "${ENABLE_CLAUDE_CODE:-false}" = "true" ]; then
        _coding_agent_install "Claude Code" claude "$CODING_AGENT_CLAUDE_INSTALLER"
    fi
    if [ "${ENABLE_ANTIGRAVITY:-false}" = "true" ]; then
        _coding_agent_install "Antigravity CLI" agy "$CODING_AGENT_AGY_INSTALLER"
    fi
    return 0
}
