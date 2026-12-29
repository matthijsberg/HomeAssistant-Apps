#!/usr/bin/env bash
set -e

export PYTHONUNBUFFERED=1
export TZ="${TZ:-Europe/Amsterdam}"

echo "=========================================================="
echo " Starting Mantis Security Agent (Home Assistant Add-on)   "
echo "=========================================================="

mkdir -p /data/cache /data/cache/trivy /data/cache/threat_models /data/reports /data/workspaces
export TRIVY_CACHE_DIR="${TRIVY_CACHE_DIR:-/data/cache/trivy}"

OPTIONS_FILE="/data/options.json"
TOKEN_FILE="/data/bearer_token.txt"

CONFIGURED_TOKEN=""
if [ -f "$OPTIONS_FILE" ]; then
    CONFIGURED_TOKEN=$(jq -r '.bearer_token // empty' "$OPTIONS_FILE")
    LF_URL=$(jq -r '.langfuse.base_url // empty' "$OPTIONS_FILE")
    LF_PK=$(jq -r '.langfuse.public_key // empty' "$OPTIONS_FILE")
    LF_SK=$(jq -r '.langfuse.secret_key // empty' "$OPTIONS_FILE")
    if [ -n "$LF_URL" ] && [ -n "$LF_PK" ] && [ -n "$LF_SK" ]; then
        export LANGFUSE_BASE_URL="$LF_URL"
        export LANGFUSE_PUBLIC_KEY="$LF_PK"
        export LANGFUSE_SECRET_KEY="$LF_SK"
        echo "[Mantis] Langfuse LLM tracing enabled ($LF_URL)"
    fi
fi

if [ -n "$CONFIGURED_TOKEN" ]; then
    export MANTIS_BEARER_TOKEN="$CONFIGURED_TOKEN"
    echo "[Mantis] Using configured bearer token from options."
else
    if [ ! -f "$TOKEN_FILE" ]; then
        python3 -c "import secrets; print(secrets.token_hex(32))" > "$TOKEN_FILE"
        chmod 600 "$TOKEN_FILE"
        TOKEN_PREVIEW="$(head -c 6 "$TOKEN_FILE")..."
        echo "[Mantis] Generated fresh persistent bearer token at $TOKEN_FILE (prefix: $TOKEN_PREVIEW)"
    fi
    MANTIS_BEARER_TOKEN="$(cat "$TOKEN_FILE")"
    export MANTIS_BEARER_TOKEN
fi

# Pre-flight bytecode compilation
python3 -m py_compile server.py

echo "[Mantis] Launching FastAPI MCP & Ingress daemon on 0.0.0.0:8000..."
exec python3 -u server.py
