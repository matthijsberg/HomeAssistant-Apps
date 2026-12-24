#!/usr/bin/env bash
set -euo pipefail

umask 077

OPTIONS_FILE="${OPTIONS_FILE:-/data/options.json}"
DATA_DIR="${DATA_DIR:-/data/open-webui}"
NGINX_CONF="/etc/nginx/nginx.conf"
INTERNAL_PORT="${OPENWEBUI_INTERNAL_PORT:-8081}"
PUBLIC_PORT="${OPENWEBUI_PUBLIC_PORT:-8788}"

mkdir -p "${DATA_DIR}" /var/log/nginx /run/nginx
chmod 700 "${DATA_DIR}"

export DATA_DIR
export WEBUI_SECRET_KEY_FILE="${DATA_DIR}/.webui_secret_key"
export PORT="${INTERNAL_PORT}"
export HOST="127.0.0.1"
export ENABLE_SIGNUP="false"
export ENABLE_API_KEYS="true"
export WEBUI_AUTH="true"
export ENABLE_PERSISTENT_CONFIG="true"
export SCARF_NO_ANALYTICS="true"
export DO_NOT_TRACK="true"
export ANONYMIZED_TELEMETRY="false"

# Read non-secret feature toggles from /data/options.json
ENABLE_OLLAMA_API="$(jq -r 'if .enable_ollama_api == true then "true" else "false" end' "${OPTIONS_FILE}" 2>/dev/null || echo "false")"
AUTO_SYNC_HA_USERS="$(jq -r 'if has("auto_sync_ha_users") then (.auto_sync_ha_users | tostring) else "true" end' "${OPTIONS_FILE}" 2>/dev/null || echo "true")"
export ENABLE_OLLAMA_API

# Generate persistent secret key with 0600 permissions if absent
if [[ ! -f "${WEBUI_SECRET_KEY_FILE}" ]]; then
    echo "[open-webui-addon] Generating persistent WEBUI_SECRET_KEY..."
    TMP_KEY="${WEBUI_SECRET_KEY_FILE}.tmp"
    openssl rand -base64 32 > "${TMP_KEY}"
    chmod 600 "${TMP_KEY}"
    mv -f "${TMP_KEY}" "${WEBUI_SECRET_KEY_FILE}"
fi
chmod 600 "${WEBUI_SECRET_KEY_FILE}"
WEBUI_SECRET_KEY="$(tr -d '\r\n' < "${WEBUI_SECRET_KEY_FILE}")"
export WEBUI_SECRET_KEY

echo "[open-webui-addon] Rendering Nginx configuration (port ${PUBLIC_PORT} -> 127.0.0.1:${INTERNAL_PORT})..."
python3 -m open_webui_addon.nginx_config \
    --options "${OPTIONS_FILE}" \
    --output "${NGINX_CONF}" \
    --listen-port "${PUBLIC_PORT}" \
    --upstream-port "${INTERNAL_PORT}"

nginx -t -c "${NGINX_CONF}"

OPENWEBUI_PID=""
NGINX_PID=""
SYNC_PID=""
SHUTTING_DOWN=0

stop_children() {
    echo "[open-webui-addon] Stopping services..."
    for pid in "${SYNC_PID}" "${NGINX_PID}" "${OPENWEBUI_PID}"; do
        if [[ -n "${pid}" ]] && kill -0 "${pid}" 2>/dev/null; then
            kill -TERM "${pid}" 2>/dev/null || true
        fi
    done
    wait || true
}

handle_signal() {
    SHUTTING_DOWN=1
    stop_children
    exit 0
}

trap 'handle_signal' SIGTERM SIGINT

FRESH_DB=0
if [[ ! -f "${DATA_DIR}/webui.db" ]]; then
    FRESH_DB=1
fi

echo "[open-webui-addon] Starting Open WebUI backend on 127.0.0.1:${INTERNAL_PORT} (ENABLE_OLLAMA_API=${ENABLE_OLLAMA_API})..."
(
    cd /app/backend
    exec uvicorn open_webui.main:app \
        --host 127.0.0.1 \
        --port "${INTERNAL_PORT}" \
        --forwarded-allow-ips "127.0.0.1" \
        --ws auto
) &
OPENWEBUI_PID=$!

# Wait for Open WebUI backend health (up to 90s for initial DB migrations)
READY=0
for _ in $(seq 1 180); do
    if ! kill -0 "${OPENWEBUI_PID}" 2>/dev/null; then
        echo "[open-webui-addon] ERROR: Open WebUI backend exited prematurely during startup." >&2
        exit 1
    fi
    if curl -fsS "http://127.0.0.1:${INTERNAL_PORT}/health" | jq -ne 'input.status == true' >/dev/null 2>&1; then
        READY=1
        break
    fi
    sleep 0.5
done

if [[ "${READY}" -ne 1 ]]; then
    echo "[open-webui-addon] ERROR: Open WebUI backend did not become healthy within 90s." >&2
    stop_children
    exit 1
fi
echo "[open-webui-addon] Open WebUI backend is healthy."

# First-boot security gate: complete initial HA admin bootstrap on localhost BEFORE exposing Nginx
if [[ "${AUTO_SYNC_HA_USERS}" == "true" && ! -f "${DATA_DIR}/.sync_api_key" ]]; then
    echo "[open-webui-addon] Running initial HA admin bootstrap before opening public proxy..."
    BOOTSTRAPPED=0
    for attempt in $(seq 1 12); do
        if python3 -m open_webui_addon.sync_worker \
            --options "${OPTIONS_FILE}" \
            --openwebui-url "http://127.0.0.1:${INTERNAL_PORT}" \
            --data-dir "${DATA_DIR}" \
            --once; then
            BOOTSTRAPPED=1
            break
        fi
        echo "[open-webui-addon] Initial bootstrap attempt ${attempt}/12 failed; retrying in 5s..." >&2
        sleep 5
    done
    if [[ "${BOOTSTRAPPED}" -ne 1 ]]; then
        echo "[open-webui-addon] ERROR: Initial HA admin bootstrap failed; refusing to expose unbootstrapped UI." >&2
        stop_children
        exit 1
    fi
    echo "[open-webui-addon] Initial HA admin bootstrap complete."
elif [[ "${AUTO_SYNC_HA_USERS}" != "true" && "${FRESH_DB}" -eq 1 ]]; then
    echo "[open-webui-addon] WARNING: auto_sync_ha_users=false on fresh DB; first user to sign up becomes admin." >&2
fi

echo "[open-webui-addon] Starting Nginx front proxy on 0.0.0.0:${PUBLIC_PORT}..."
nginx -g "daemon off;" -c "${NGINX_CONF}" &
NGINX_PID=$!

echo "[open-webui-addon] Starting HA -> Hermes -> Open WebUI user sync worker..."
python3 -m open_webui_addon.sync_worker \
    --options "${OPTIONS_FILE}" \
    --openwebui-url "http://127.0.0.1:${INTERNAL_PORT}" \
    --data-dir "${DATA_DIR}" &
SYNC_PID=$!

# Supervise all child processes safely under set -e; any unexpected exit forces non-zero container exit
EXIT_CODE=0
wait -n "${OPENWEBUI_PID}" "${NGINX_PID}" "${SYNC_PID}" || EXIT_CODE=$?
if [[ "${SHUTTING_DOWN}" -eq 1 ]]; then
    exit 0
fi
echo "[open-webui-addon] Child process exited unexpectedly (code=${EXIT_CODE}); shutting down..." >&2
stop_children
if [[ "${EXIT_CODE}" -eq 0 ]]; then
    exit 1
fi
exit "${EXIT_CODE}"
