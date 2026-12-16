#!/usr/bin/env bash
set -euo pipefail

RUNTIME_CONFIG="/tmp/gateway-options.json"
SETTINGS_FILE="/etc/searxng/settings.yml"

echo "[searxng-web] Generating SearXNG configuration from /data/options.json..."
/opt/gateway-venv/bin/python -m searxng_web.config "${RUNTIME_CONFIG}"
chown searxng:searxng "${SETTINGS_FILE}" "${RUNTIME_CONFIG}"
chmod 600 "${SETTINGS_FILE}"
chmod 640 "${RUNTIME_CONFIG}"
chown -R searxng:searxng /var/cache/searxng

SEARXNG_PID=""
GATEWAY_PID=""

stop_children() {
    echo "[searxng-web] Stopping services..."
    for pid in "${GATEWAY_PID}" "${SEARXNG_PID}"; do
        if [[ -n "${pid}" ]] && kill -0 "${pid}" 2>/dev/null; then
            kill -TERM "${pid}" 2>/dev/null || true
        fi
    done
    wait || true
}

trap 'stop_children; exit 0' SIGTERM SIGINT

echo "[searxng-web] Starting SearXNG (Granian WSGI on 127.0.0.1:8888)..."
su -s /bin/sh searxng -c '
    cd /opt/searxng
    export SEARXNG_SETTINGS_PATH="/etc/searxng/settings.yml"
    export GRANIAN_INTERFACE="wsgi"
    export GRANIAN_HOST="127.0.0.1"
    export GRANIAN_PORT="8888"
    export GRANIAN_WEBSOCKETS="false"
    export GRANIAN_BLOCKING_THREADS="4"
    exec /opt/searxng-venv/bin/granian searx.webapp:app
' &
SEARXNG_PID=$!

# Wait for internal SearXNG to come up (up to 30s)
READY=0
for _ in $(seq 1 60); do
    if ! kill -0 "${SEARXNG_PID}" 2>/dev/null; then
        echo "[searxng-web] ERROR: SearXNG exited prematurely during startup." >&2
        exit 1
    fi
    if curl -fsS http://127.0.0.1:8888/healthz >/dev/null 2>&1 || curl -fsS http://127.0.0.1:8888/ >/dev/null 2>&1; then
        READY=1
        break
    fi
    sleep 0.5
done

if [[ "${READY}" -ne 1 ]]; then
    echo "[searxng-web] ERROR: SearXNG did not become ready within 30s." >&2
    stop_children
    exit 1
fi
echo "[searxng-web] SearXNG is ready on 127.0.0.1:8888."

echo "[searxng-web] Starting Web Gateway (Uvicorn on 0.0.0.0:8080)..."
su -s /bin/sh searxng -c '
    export GATEWAY_OPTIONS_PATH="/tmp/gateway-options.json"
    export SEARXNG_INTERNAL_URL="http://127.0.0.1:8888"
    exec /opt/gateway-venv/bin/uvicorn searxng_web.app:app --host 0.0.0.0 --port 8080 --no-access-log
' &
GATEWAY_PID=$!

# Supervise both processes: exit non-zero if either dies so HA Supervisor restarts the container
wait -n "${SEARXNG_PID}" "${GATEWAY_PID}"
EXIT_CODE=$?
echo "[searxng-web] Child process exited (code=${EXIT_CODE}); shutting down..." >&2
stop_children
exit "${EXIT_CODE}"
