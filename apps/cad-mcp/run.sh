#!/usr/bin/env bash
set -euo pipefail

export PYTHONUNBUFFERED=1
export TZ="${TZ:-UTC}"
export LIBGL_ALWAYS_SOFTWARE="${LIBGL_ALWAYS_SOFTWARE:-1}"
export XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-/data/cad-config}"
export XDG_CACHE_HOME="${XDG_CACHE_HOME:-/data/cad-cache}"
export XDG_DATA_HOME="${XDG_DATA_HOME:-/data/cad-data}"

# Keep ephemeral render/export temp files inside a dedicated app-owned scratch subdir
# outside /data (so HA backups stay lean and an inherited TMPDIR is never cleaned).
TMP_BASE="${TMPDIR:-/tmp}"
APP_TMPDIR="${TMP_BASE%/}/cad-mcp"
export TMPDIR="$APP_TMPDIR"

mkdir -p "$XDG_CONFIG_HOME" "$XDG_CACHE_HOME" "$XDG_DATA_HOME" "$APP_TMPDIR"
find "$APP_TMPDIR" -mindepth 1 -maxdepth 1 -type f -mtime +1 -delete 2>/dev/null || true
find "$APP_TMPDIR" -mindepth 1 -maxdepth 1 -type d -name 'b123d_*' -mtime +1 -exec rm -rf {} + 2>/dev/null || true

echo "=========================================================="
echo " Starting CAD Headless MCP (Home Assistant App)           "
echo "=========================================================="

OPTIONS_FILE="${CAD_MCP_OPTIONS_FILE:-/data/options.json}"
TOKEN_FILE="${CAD_MCP_TOKEN_FILE:-/data/bearer_token.txt}"
PYTHON_BIN="${CAD_MCP_PYTHON:-/opt/venv/bin/python3}"
BUILD123D_BIN="${CAD_MCP_BUILD123D_BIN:-/opt/venv/bin/build123d-mcp}"
APP_SRC_DIR="${CAD_MCP_SRC_DIR:-/opt/cad-mcp/src/cad_mcp_app}"

CONFIGURED_TOKEN=""
WORKSPACE_ROOT="/share/cad"
if [ -f "$OPTIONS_FILE" ]; then
    CONFIGURED_TOKEN="$(jq -r '.bearer_token // empty' "$OPTIONS_FILE" | tr -d '[:space:]')"
    CONFIGURED_WS="$(jq -r '.workspace_root // empty' "$OPTIONS_FILE")"
    if [ -n "$CONFIGURED_WS" ]; then
        WORKSPACE_ROOT="$CONFIGURED_WS"
    fi
fi

mkdir -p "$WORKSPACE_ROOT" 2>/dev/null || true

if [ -n "$CONFIGURED_TOKEN" ]; then
    export CAD_MCP_BEARER_TOKEN="$CONFIGURED_TOKEN"
    echo "[CAD-MCP] Using bearer token from add-on options."
else
    EXISTING_TOKEN=""
    if [ -f "$TOKEN_FILE" ]; then
        EXISTING_TOKEN="$(tr -d '[:space:]' < "$TOKEN_FILE" || true)"
    fi
    # Atomic, owner-only (0600) provisioning; regenerate if missing, empty, or whitespace-only
    if [ -z "$EXISTING_TOKEN" ]; then
        (
            umask 077
            TMP_TOKEN="${TOKEN_FILE}.tmp.$$"
            "$PYTHON_BIN" -c "import secrets; print(secrets.token_hex(32))" > "$TMP_TOKEN"
            mv -f "$TMP_TOKEN" "$TOKEN_FILE"
        )
        echo "[CAD-MCP] Generated persistent bearer token at $TOKEN_FILE."
    else
        chmod 600 "$TOKEN_FILE"
    fi
    RESOLVED_TOKEN="$(tr -d '[:space:]' < "$TOKEN_FILE")"
    if [ -z "$RESOLVED_TOKEN" ]; then
        echo "[CAD-MCP] FATAL: Bearer token file $TOKEN_FILE is empty after provisioning." >&2
        exit 1
    fi
    export CAD_MCP_BEARER_TOKEN="$RESOLVED_TOKEN"
fi

if [ "${CAD_MCP_RUN_SH_NO_EXEC:-0}" = "1" ]; then
    echo "[CAD-MCP] CAD_MCP_RUN_SH_NO_EXEC=1 set; exiting before server launch (test mode)."
    exit 0
fi

echo "[CAD-MCP] build123d-mcp version: $("$BUILD123D_BIN" --version 2>&1 || echo 'unavailable')"

# Fail-fast pre-flight compile check
"$PYTHON_BIN" -m compileall -q "$APP_SRC_DIR"

echo "[CAD-MCP] Launching Streamable HTTP MCP server on 0.0.0.0:8000..."
exec "$PYTHON_BIN" -m cad_mcp_app.server
