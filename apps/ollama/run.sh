#!/usr/bin/env bashio

ADDON_VER=$(bashio::addon.version 2>/dev/null || echo "0.40.21")
bashio::log.info "Starting Ollama (Vulkan) Add-on v${ADDON_VER}..."

# --- Software Versions ---
if command -v ollama >/dev/null 2>&1; then
    # ollama --version prints a "could not connect" warning before the version line;
    # suppress stderr and extract only the version number
    OLLAMA_VER=$(ollama --version 2>/dev/null | grep -o '[0-9]\+\.[0-9]\+\.[0-9]\+' | head -1 || true)
    bashio::log.info "Ollama: ${OLLAMA_VER:-unknown}"
else
    bashio::log.warning "Ollama binary not found!"
fi

bashio::log.info "Kernel: $(uname -r)"
bashio::log.info "Python: $(python3 --version 2>&1)"

MESA_PKG_VER=$(dpkg -l mesa-vulkan-drivers 2>/dev/null | awk '/^ii/ {print $3}' || true)
if [ -n "$MESA_PKG_VER" ]; then
    bashio::log.info "Mesa (mesa-vulkan-drivers pkg): $MESA_PKG_VER"
fi

# --- Helper: Resolve Vulkan ICD file across Mesa 24/25/26 naming conventions ---
find_vulkan_icd() {
    local prefix="$1"
    local candidate
    for candidate in \
        "/usr/share/vulkan/icd.d/${prefix}_icd.json" \
        "/usr/share/vulkan/icd.d/${prefix}_icd.x86_64.json" \
        "/usr/share/vulkan/icd.d/${prefix}_icd.aarch64.json"; do
        if [ -f "$candidate" ]; then
            printf '%s' "$candidate"
            return 0
        fi
    done
    for candidate in /usr/share/vulkan/icd.d/"${prefix}"_icd*.json; do
        if [ -f "$candidate" ]; then
            printf '%s' "$candidate"
            return 0
        fi
    done
    return 1
}

# --- 0. Persistent State & Environment Setup ---
mkdir -p /data/ollama_state /share/ollama_models
if [ ! -L /root/.ollama ]; then
    rm -rf /root/.ollama
    ln -s /data/ollama_state /root/.ollama
fi

export OLLAMA_HOST="0.0.0.0:11434"
export OLLAMA_MODELS="/share/ollama_models"

# Load Config
KEEP_ALIVE=$(bashio::config 'keep_alive')
NUM_PARALLEL=$(bashio::config 'num_parallel')
MAX_LOADED_MODELS=$(bashio::config 'max_loaded_models')
NUM_CTX=$(bashio::config 'context_length')
GPU_OVERHEAD=$(bashio::config 'gpu_overhead')
LOG_LEVEL=$(bashio::config 'log_level')
CUSTOM_MODEL_NAME=$(bashio::config 'custom_model_name' '')
DISABLE_FP16=$(bashio::config 'disable_fp16')
DISABLE_BF16=$(bashio::config 'disable_bf16')
DISABLE_FA=$(bashio::config 'disable_flash_attention')
KV_CACHE_TYPE=$(bashio::config 'kv_cache_type' 'q8_0')
ENABLE_VULKAN=$(bashio::config 'enable_vulkan')

export OLLAMA_KEEP_ALIVE="$KEEP_ALIVE"
export OLLAMA_NUM_PARALLEL="$NUM_PARALLEL"
export OLLAMA_MAX_LOADED_MODELS="$MAX_LOADED_MODELS"
# 0 = auto-detect based on available VRAM (Ollama default behaviour)
if [ "$NUM_CTX" -gt 0 ] 2>/dev/null; then
    export OLLAMA_CONTEXT_LENGTH="$NUM_CTX"
fi
export OLLAMA_GPU_OVERHEAD="$GPU_OVERHEAD"

# Set Bashio Log Level to info so startup logs always show
bashio::log.level "info"

# Configure Ollama Logging based on level
if [ "$LOG_LEVEL" = "debug" ] || [ "$LOG_LEVEL" = "trace" ]; then
    export OLLAMA_DEBUG="1"
else
    export OLLAMA_DEBUG="0"
fi

# --- 1. Hardware Check & Vulkan Acceleration ---
if [ "$ENABLE_VULKAN" = "true" ]; then
    bashio::log.info "Checking for Vulkan support..."

    if command -v vulkaninfo >/dev/null 2>&1; then
        VULKAN_SUMMARY=$(vulkaninfo --summary 2>/dev/null || true)
        if echo "$VULKAN_SUMMARY" | grep -iq "GPU"; then
            GPU_NAME=$(echo "$VULKAN_SUMMARY" | grep "deviceName" | cut -d'=' -f2 | xargs || true)
            DRIVER_VER=$(echo "$VULKAN_SUMMARY" | grep "driverVersion" | cut -d'=' -f2 | xargs || true)
            API_VER=$(echo "$VULKAN_SUMMARY" | grep "apiVersion" | cut -d'=' -f2 | xargs || true)

            bashio::log.info "Vulkan GPU detected: $GPU_NAME"
            bashio::log.info "Mesa Driver Version: $DRIVER_VER"
            bashio::log.info "API Version: $API_VER"

            export OLLAMA_VULKAN=1
            export OLLAMA_IGPU_ENABLE=1
            export OLLAMA_SCHED_SPREAD=1

            # Dynamically resolve vendor ICD (handles Mesa 26.3+ intel_icd.json and legacy intel_icd.x86_64.json)
            # Filters out llvmpipe software rasterizer to prevent CPU fallback and false multi-device splits
            ICD_FILE=""
            if echo "$GPU_NAME" | grep -iq "intel"; then
                ICD_FILE=$(find_vulkan_icd "intel" || true)
            elif echo "$GPU_NAME" | grep -iq "radeon\|amd"; then
                ICD_FILE=$(find_vulkan_icd "radeon" || true)
            fi

            if [ -n "$ICD_FILE" ] && [ -f "$ICD_FILE" ]; then
                export VK_DRIVER_FILES="$ICD_FILE"
                export VK_ICD_FILENAMES="$ICD_FILE"
                bashio::log.info "Pinned Vulkan ICD: $ICD_FILE (llvmpipe excluded)"
            else
                bashio::log.warning "No vendor-specific Vulkan ICD matched; falling back to default loader with GGML_VK_VISIBLE_DEVICES=0"
                export GGML_VK_VISIBLE_DEVICES="0"
            fi

            # Unified host memory access for iGPU (avoids artificial VRAM caps and gives 10-15% throughput boost)
            export GGML_VK_PREFER_HOST_MEMORY=1

            # Persistent Mesa shader cache on persistent NVMe storage (eliminates first-token stutter)
            mkdir -p "/share/ollama_models/.mesa_cache"
            export MESA_SHADER_CACHE_DIR="/share/ollama_models/.mesa_cache"
            export MESA_SHADER_CACHE_MAX_SIZE="2G"
            export ANV_ENABLE_PIPELINE_CACHE=1

            # Intel iGPU correctness fixes (prevents garbage output and GPU TDR crashes)
            export GGML_VK_DISABLE_INTEGER_DOT_PRODUCT=1
            export GGML_VK_DISABLE_COOPMAT=1
            export GGML_VK_DISABLE_COOPMAT2=1

            # Performance: exact VRAM measurement — fits more model layers on-GPU
            export OLLAMA_NEW_ENGINE=1

            # FP16 precision control
            if [ "$DISABLE_FP16" = "true" ]; then
                export GGML_VK_DISABLE_F16=1
                bashio::log.info "Precision Tweak: FP16 Disabled"
            fi

            # BF16 precision control
            if [ "$DISABLE_BF16" = "true" ]; then
                export GGML_VK_DISABLE_BFLOAT16=1
                bashio::log.info "Precision Tweak: BF16 Disabled"
            fi

            bashio::log.info "Enabled OLLAMA_VULKAN=1, OLLAMA_IGPU_ENABLE=1, NEW_ENGINE, PREFER_HOST_MEMORY, DISABLE_INTEGER_DOT_PRODUCT, DISABLE_COOPMAT, DISABLE_COOPMAT2"

            if [ "$OLLAMA_DEBUG" = "1" ]; then
                vulkaninfo --summary 2>&1 || true
            fi
        else
            bashio::log.warning "Vulkan tools installed, but no GPU detected via vulkaninfo."
            export OLLAMA_VULKAN=0
        fi
    else
        bashio::log.warning "vulkaninfo not found. Cannot verify Vulkan support explicitly."
        export OLLAMA_VULKAN=0
    fi
else
    bashio::log.info "Vulkan acceleration disabled by configuration (CPU mode)."
    export OLLAMA_VULKAN=0
fi

# Performance: Flash Attention + configurable KV cache quantization (applies to both GPU & CPU modes)
if [ "$DISABLE_FA" = "true" ]; then
    export OLLAMA_FLASH_ATTENTION=0
    bashio::log.info "Flash Attention Disabled"
else
    export OLLAMA_FLASH_ATTENTION=1
    export OLLAMA_KV_CACHE_TYPE="${KV_CACHE_TYPE:-q8_0}"
    bashio::log.info "Flash Attention enabled, KV cache type: ${OLLAMA_KV_CACHE_TYPE}"
fi

if [ -d "/dev/dri" ]; then
    bashio::log.info "/dev/dri exists. GPU device files are present."
else
    bashio::log.warning "ATTENTION: /dev/dri missing. GPU might not be accessible."
fi

# --- 2. Start Ollama (Background, preserving actual ollama PID) ---
bashio::log.info "Starting Ollama server (Vulkan: ${OLLAMA_VULKAN:-0}, Log Level: $LOG_LEVEL)..."

if [ "$LOG_LEVEL" = "warning" ]; then
    # More verbose than info: shows all standard logs including HTTP requests
    OLLAMA_VULKAN=${OLLAMA_VULKAN:-0} ollama serve &
else
    # Filter noisy GIN access logs without masking ollama serve's PID via a pipe
    OLLAMA_VULKAN=${OLLAMA_VULKAN:-0} ollama serve > >(grep --line-buffered -v "\[GIN\]") 2>&1 &
fi
PID=$!

# Graceful shutdown handler
WEB_PID=""
WATCHDOG_PID=""
INIT_PID=""
SHUTTING_DOWN=0
stop_children() {
    [ -n "$INIT_PID" ] && kill "$INIT_PID" 2>/dev/null || true
    [ -n "$WATCHDOG_PID" ] && kill "$WATCHDOG_PID" 2>/dev/null || true
    [ -n "$WEB_PID" ] && kill "$WEB_PID" 2>/dev/null || true
    kill "$PID" 2>/dev/null || true
}
on_signal() {
    SHUTTING_DOWN=1
    bashio::log.info "Shutting down Ollama (Vulkan) Add-on..."
    stop_children
    if [ -z "$WEB_PID" ]; then
        [ -n "$INIT_PID" ] && wait "$INIT_PID" 2>/dev/null || true
        wait "$PID" 2>/dev/null || true
        exit 0
    fi
}
trap on_signal SIGTERM SIGINT

# Wait for API to be ready (bounded timeout + liveness check)
bashio::log.info "Waiting for Ollama API..."
READY=0
for _ in $(seq 1 60); do
    [ "$SHUTTING_DOWN" -eq 1 ] && exit 0
    if ! kill -0 "$PID" 2>/dev/null; then
        bashio::log.error "Ollama server exited unexpectedly during startup."
        exit 1
    fi
    if curl -s -f --max-time 2 "http://127.0.0.1:11434/" > /dev/null 2>&1; then
        READY=1
        break
    fi
    sleep 1
done
[ "$SHUTTING_DOWN" -eq 1 ] && exit 0
if [ "$READY" -ne 1 ]; then
    bashio::log.error "Timed out waiting for Ollama API on port 11434."
    stop_children
    wait "$PID" 2>/dev/null || true
    exit 1
fi
bashio::log.info "Ollama is online!"

# --- 3. Model Management (non-fatal per model so one bad tag cannot down the server) ---
MODEL=$(bashio::config 'model')

# Handle Custom Model
if [ "$MODEL" = "Other" ]; then
    if [ -z "$CUSTOM_MODEL_NAME" ]; then
        bashio::log.info "Model set to 'Other' and 'custom_model_name' is empty. Skipping automatic model download."
        MODEL=""
    else
        MODEL="$CUSTOM_MODEL_NAME"
        bashio::log.info "Using custom model: $MODEL"
    fi
fi

model_is_installed() {
    local target="$1"
    local installed
    installed=$(ollama list 2>/dev/null | awk 'NR>1 {print $1}' || true)
    if echo "$installed" | grep -Fxq "$target"; then
        return 0
    fi
    if [[ "$target" != *:* ]] && echo "$installed" | grep -Fxq "${target}:latest"; then
        return 0
    fi
    return 1
}

WATCHDOG_MODEL=""
IFS=',' read -ra MODEL_ARRAY <<< "$MODEL"
for RAW_MODEL in "${MODEL_ARRAY[@]}"; do
    [ "$SHUTTING_DOWN" -eq 1 ] && exit 0
    SINGLE_MODEL=$(echo "$RAW_MODEL" | xargs || true)

    if [ -n "$SINGLE_MODEL" ]; then
        bashio::log.info "Checking model: $SINGLE_MODEL"

        if model_is_installed "$SINGLE_MODEL"; then
            bashio::log.info "Model '$SINGLE_MODEL' already present."
        else
            bashio::log.info "Downloading '$SINGLE_MODEL'. This may take a while..."
            ollama pull "$SINGLE_MODEL" &
            INIT_PID=$!
            PULL_RC=0
            wait "$INIT_PID" || PULL_RC=$?
            INIT_PID=""
            [ "$SHUTTING_DOWN" -eq 1 ] && exit 0
            if [ "$PULL_RC" -eq 0 ]; then
                bashio::log.info "Download of '$SINGLE_MODEL' complete."
            else
                bashio::log.error "Failed to download '$SINGLE_MODEL' — continuing startup so other models remain available."
                continue
            fi
        fi

        [ "$SHUTTING_DOWN" -eq 1 ] && exit 0
        if [ -z "$WATCHDOG_MODEL" ]; then
            WATCHDOG_MODEL="$SINGLE_MODEL"
        fi

        bashio::log.info "Preloading '$SINGLE_MODEL' into memory..."
        PRELOAD_PAYLOAD=$(jq -n --arg model "$SINGLE_MODEL" --arg keep_alive "$KEEP_ALIVE" \
            '{model: $model, keep_alive: $keep_alive}')
        curl -s -f --max-time 300 -X POST "http://127.0.0.1:11434/api/generate" \
            -H "Content-Type: application/json" \
            -d "$PRELOAD_PAYLOAD" > /dev/null &
        INIT_PID=$!
        PRELOAD_RC=0
        wait "$INIT_PID" || PRELOAD_RC=$?
        INIT_PID=""
        [ "$SHUTTING_DOWN" -eq 1 ] && exit 0
        if [ "$PRELOAD_RC" -ne 0 ]; then
            bashio::log.warning "Preload of '$SINGLE_MODEL' failed or timed out — model will load on demand."
        fi
    fi
done

[ "$SHUTTING_DOWN" -eq 1 ] && exit 0

# --- 4. Keep Running ---
bashio::log.info "Ready to serve. Keep-alive set to: $KEEP_ALIVE"

# --- 5. Start Web UI ---
bashio::log.info "Starting Web UI..."
python3 -u /opt/ollama-webui/web_server.py 2>&1 &
WEB_PID=$!
[ "$SHUTTING_DOWN" -eq 1 ] && { kill "$WEB_PID" 2>/dev/null || true; wait "$WEB_PID" 2>/dev/null || true; exit 0; }

# --- 6. Watchdog: Detect silent inference hangs ---
WATCHDOG_MAX_TRIGGERS=3       # max restarts allowed within the window
WATCHDOG_WINDOW=1800          # rolling window in seconds (30 minutes)
WATCHDOG_TRIGGER_FILE="/tmp/ollama_watchdog_triggers"
if [ -n "$WATCHDOG_MODEL" ]; then
    (
        sleep 120  # Grace period — allow model to fully warm up first
        while true; do
            sleep 300  # Check every 5 minutes
            if ! kill -0 "$PID" 2>/dev/null; then
                break  # Ollama already exited; nothing to do
            fi
            # Only probe if the model is currently loaded — avoids resetting the
            # keep_alive unload timer when the model has intentionally been unloaded
            PS_RESPONSE=$(curl -s --max-time 10 http://127.0.0.1:11434/api/ps 2>&1 || true)
            if ! echo "$PS_RESPONSE" | jq -e --arg m "$WATCHDOG_MODEL" \
                '.models[]? | select(.name == $m or .name == ($m + ":latest"))' >/dev/null 2>&1; then
                bashio::log.info "Watchdog: model '${WATCHDOG_MODEL}' not loaded (keep_alive expired), skipping check."
                continue
            fi

            bashio::log.info "Watchdog: checking model '${WATCHDOG_MODEL}' health..."
            PROBE_PAYLOAD=$(jq -n --arg model "$WATCHDOG_MODEL" \
                '{model: $model, prompt: "hi", stream: false, options: {num_predict: 1}}')
            RESPONSE=$(curl -s --max-time 60 -X POST http://127.0.0.1:11434/api/generate \
                -H "Content-Type: application/json" \
                -d "$PROBE_PAYLOAD" 2>&1 || true)
            if echo "$RESPONSE" | jq -e 'has("response")' >/dev/null 2>&1; then
                bashio::log.info "Watchdog: model healthy."
            else
                bashio::log.warning "Watchdog: model '${WATCHDOG_MODEL}' is unresponsive (no 'response' field)."

                # Count triggers within the rolling window
                NOW=$(date +%s)
                echo "$NOW" >> "$WATCHDOG_TRIGGER_FILE"

                RECENT_COUNT=0
                FRESH_LINES=""
                while IFS= read -r T; do
                    if [ -n "$T" ] && [ $((NOW - T)) -le $WATCHDOG_WINDOW ]; then
                        FRESH_LINES="${FRESH_LINES}${T}\n"
                        RECENT_COUNT=$((RECENT_COUNT + 1))
                    fi
                done < "$WATCHDOG_TRIGGER_FILE"
                printf "%b" "$FRESH_LINES" > "$WATCHDOG_TRIGGER_FILE"

                if [ "$RECENT_COUNT" -gt "$WATCHDOG_MAX_TRIGGERS" ]; then
                    bashio::log.error "Watchdog: FATAL — model unresponsive ${RECENT_COUNT} times in the last $((WATCHDOG_WINDOW / 60)) minutes (limit: ${WATCHDOG_MAX_TRIGGERS}). Giving up to avoid restart loop. Please check the logs and restart the addon manually."
                    break
                fi

                bashio::log.warning "Watchdog: triggering restart (${RECENT_COUNT}/${WATCHDOG_MAX_TRIGGERS} within $((WATCHDOG_WINDOW / 60))m window)..."
                kill "$PID" "$WEB_PID" 2>/dev/null || true
                exit 1
            fi
        done
    ) &
    WATCHDOG_PID=$!
else
    bashio::log.info "Watchdog: no default model configured; health probe disabled."
fi

# Exit as soon as either essential service (Ollama or Web UI) exits so Supervisor can restart cleanly
EXIT_STATUS=0
wait -n "$PID" "$WEB_PID" || EXIT_STATUS=$?

if [ "$SHUTTING_DOWN" -eq 1 ]; then
    wait "$PID" 2>/dev/null || true
    wait "$WEB_PID" 2>/dev/null || true
    [ -n "$WATCHDOG_PID" ] && wait "$WATCHDOG_PID" 2>/dev/null || true
    exit 0
fi

bashio::log.error "A required service exited unexpectedly (status: ${EXIT_STATUS}); terminating remaining services..."
[ -n "$WATCHDOG_PID" ] && kill "$WATCHDOG_PID" 2>/dev/null || true
kill "$PID" "$WEB_PID" 2>/dev/null || true
wait "$PID" 2>/dev/null || true
wait "$WEB_PID" 2>/dev/null || true
[ -n "$WATCHDOG_PID" ] && wait "$WATCHDOG_PID" 2>/dev/null || true
if [ "$EXIT_STATUS" -eq 0 ]; then
    exit 1
fi
exit "$EXIT_STATUS"
