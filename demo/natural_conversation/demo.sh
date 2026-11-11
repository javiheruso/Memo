#!/usr/bin/env bash
# Local-only demo stack: existing Ollama + isolated Speaches STT + Memo.
#
# This script never writes .env and never starts a second Ollama server. It
# starts Speaches only when the loopback :8001 health check says it is down,
# and starts Memo on loopback :8099 with an explicit disposable SQLite demo
# database. All provider seams are pinned by the Python CLI before the app
# imports its settings, so a developer .env cannot silently select an external
# LLM, embedder, interpreter or TTS provider.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

DEMO_HOST="127.0.0.1"
DEMO_PORT="8099"
STT_HOST="127.0.0.1"
STT_PORT="8001"
STT_BASE_URL="http://${STT_HOST}:${STT_PORT}/v1"
STT_MODEL="Systran/faster-whisper-small"
LLM_BASE_URL="http://127.0.0.1:11434/v1"
LLM_MODEL="qwen2.5:7b-instruct"
DB_PATH="${MEMO_DEMO_DB:-/tmp/memo-natural-conversation/memo-demo.sqlite3}"

STT_SERVER_DIR="${MEMO_STT_SERVER_DIR:-$HOME/.local/share/memo-stt/speaches}"
STT_HOME_DIR="${MEMO_STT_HOME_DIR:-$HOME/.local/share/memo-stt/hf-home}"
STT_CACHE_DIR="${MEMO_STT_CACHE_DIR:-$HOME/.local/share/memo-stt/hf-cache}"
RUN_DIR="${MEMO_DEMO_RUN_DIR:-$HOME/.local/share/memo-stt/run}"

APP_PID_FILE="$RUN_DIR/memo-demo.pid"
APP_LOG="$RUN_DIR/memo-demo.log"
STT_PID_FILE="$RUN_DIR/speaches.pid"
STT_LOG="$RUN_DIR/speaches.log"

mkdir -p "$RUN_DIR"

log() { printf '%s\n' "$*"; }
fail() { printf 'error: %s\n' "$*" >&2; exit 1; }

is_up() {
    curl -fsS --max-time 2 "$1" >/dev/null 2>&1
}

pid_matches() {
    local pid="$1" marker="$2"
    [ -r "/proc/$pid/cmdline" ] || return 1
    tr '\0' ' ' <"/proc/$pid/cmdline" | grep -Fq "$marker"
}

stop_pid_file() {
    local pid_file="$1" marker="$2" name="$3"
    if [ ! -f "$pid_file" ]; then
        log "$name: no pid file, nothing to stop"
        return 0
    fi
    local pid
    pid="$(cat "$pid_file")"
    if ! pid_matches "$pid" "$marker"; then
        log "$name: pid $pid does not match $marker; leaving it alone"
        rm -f "$pid_file"
        return 0
    fi
    log "$name: stopping pid $pid"
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 20); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.5
    done
    if kill -0 "$pid" 2>/dev/null; then
        log "$name: pid $pid did not exit after TERM; sending KILL"
        kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$pid_file"
}

check_ollama() {
    if ! is_up "${LLM_BASE_URL}/models"; then
        fail "Ollama is not reachable at ${LLM_BASE_URL}. This script never starts a second Ollama server. Start the existing service yourself (for example 'ollama serve' or your usual user service) and retry."
    fi
    if ! curl -fsS --max-time 2 "${LLM_BASE_URL}/models" | grep -Fq "\"${LLM_MODEL}\""; then
        fail "Ollama is up but ${LLM_MODEL} is not listed. Pull exactly that model with 'ollama pull ${LLM_MODEL}' or update the demo script intentionally."
    fi
    log "Ollama: ${LLM_MODEL} at ${LLM_BASE_URL} (loopback, not managed by this script)"
}

stt_model_present() {
    curl -fsS --max-time 3 "$STT_BASE_URL/models" 2>/dev/null | grep -Fq "\"${STT_MODEL}\""
}

start_stt() {
    if is_up "http://${STT_HOST}:${STT_PORT}/health"; then
        log "STT: already healthy at http://${STT_HOST}:${STT_PORT}"
    else
        if ss -ltn 2>/dev/null | grep -q "${STT_HOST}:${STT_PORT} "; then
            fail "port ${STT_HOST}:${STT_PORT} is in use by a service that is not a healthy Speaches server"
        fi
        [ -x "$STT_SERVER_DIR/.venv/bin/uvicorn" ] \
            || fail "Speaches is not installed at $STT_SERVER_DIR. See demo/natural_conversation/README.md for the isolated install steps."
        [ -x /usr/sbin/start-stop-daemon ] \
            || fail "start-stop-daemon is required to background the STT server"

        log "STT: starting Speaches (CPU int8, model ${STT_MODEL}) on ${STT_HOST}:${STT_PORT}"
        env \
            HF_HOME="$STT_HOME_DIR" \
            HF_HUB_CACHE="$STT_CACHE_DIR" \
            UVICORN_HOST="$STT_HOST" \
            UVICORN_PORT="$STT_PORT" \
            LOG_LEVEL=info \
            ENABLE_UI=false \
            CUDA_VISIBLE_DEVICES="" \
            WHISPER__INFERENCE_DEVICE=cpu \
            WHISPER__COMPUTE_TYPE=int8 \
            WHISPER__CPU_THREADS="${MEMO_STT_CPU_THREADS:-8}" \
            PRELOAD_MODELS="[\"${STT_MODEL}\"]" \
            /usr/sbin/start-stop-daemon --start --background --make-pidfile \
                --pidfile "$STT_PID_FILE" --output "$STT_LOG" \
                --chdir "$STT_SERVER_DIR" \
                --startas "$STT_SERVER_DIR/.venv/bin/uvicorn" -- \
                --factory --host "$STT_HOST" --port "$STT_PORT" \
                speaches.main:create_app

        for _ in $(seq 1 90); do
            is_up "http://${STT_HOST}:${STT_PORT}/health" && break
            sleep 1
        done
        is_up "http://${STT_HOST}:${STT_PORT}/health" \
            || { tail -n 20 "$STT_LOG" >&2 || true; fail "Speaches did not become healthy; see $STT_LOG"; }
    fi

    stt_model_present \
        || fail "Speaches is healthy but ${STT_MODEL} is not installed. See demo/natural_conversation/README.md; the demo never downloads models on your behalf."
    log "STT: ${STT_MODEL} at ${STT_BASE_URL} (loopback, CPU int8)"

    local extra
    extra="$(find "$STT_CACHE_DIR" -maxdepth 1 -type d -name 'models--*' ! -name 'models--Systran--faster-whisper-small' 2>/dev/null || true)"
    if [ -n "$extra" ]; then
        log "warning: additional Hugging Face model caches exist under $STT_CACHE_DIR:"
        printf '%s\n' "$extra" >&2
    fi
}

start_app() {
    if is_up "http://${DEMO_HOST}:${DEMO_PORT}/api/v1/health"; then
        fail "Memo is already running at http://${DEMO_HOST}:${DEMO_PORT}; run '$0 stop' first"
    fi
    if ss -ltn 2>/dev/null | grep -q "${DEMO_HOST}:${DEMO_PORT} "; then
        fail "port ${DEMO_HOST}:${DEMO_PORT} is in use by another process"
    fi
    [ -x "$REPO_ROOT/.venv/bin/python" ] \
        || fail "the Memo virtualenv is missing at $REPO_ROOT/.venv"
    [ -x /usr/sbin/start-stop-daemon ] \
        || fail "start-stop-daemon is required to background the Memo app"

    log "Memo: starting on http://${DEMO_HOST}:${DEMO_PORT} with disposable DB $DB_PATH"
    /usr/sbin/start-stop-daemon --start --background --make-pidfile \
        --pidfile "$APP_PID_FILE" --output "$APP_LOG" \
        --chdir "$REPO_ROOT" \
        --startas "$REPO_ROOT/.venv/bin/python" -- \
        -m demo.natural_conversation.cli --database "$DB_PATH" run \
        --host "$DEMO_HOST" --port "$DEMO_PORT" \
        --llm-base-url "$LLM_BASE_URL" --llm-model "$LLM_MODEL" \
        --stt-base-url "$STT_BASE_URL" --stt-model "$STT_MODEL"

    for _ in $(seq 1 60); do
        is_up "http://${DEMO_HOST}:${DEMO_PORT}/api/v1/health" && break
        sleep 1
    done
    is_up "http://${DEMO_HOST}:${DEMO_PORT}/api/v1/health" \
        || { tail -n 30 "$APP_LOG" >&2 || true; fail "Memo did not become healthy; see $APP_LOG"; }

    log "Memo: ready at http://${DEMO_HOST}:${DEMO_PORT}/chat"
    log "Stop with: $0 stop"
}

status() {
    if is_up "${LLM_BASE_URL}/models"; then
        log "Ollama: up at ${LLM_BASE_URL} (not managed by this script)"
    else
        log "Ollama: down at ${LLM_BASE_URL}"
    fi

    if is_up "http://${STT_HOST}:${STT_PORT}/health"; then
        if stt_model_present; then
            log "STT: up at ${STT_BASE_URL} with ${STT_MODEL}"
        else
            log "STT: up at ${STT_BASE_URL} but ${STT_MODEL} is missing"
        fi
    else
        log "STT: down at ${STT_BASE_URL}"
    fi

    if is_up "http://${DEMO_HOST}:${DEMO_PORT}/api/v1/health"; then
        log "Memo: up at http://${DEMO_HOST}:${DEMO_PORT}/chat"
    else
        log "Memo: down at http://${DEMO_HOST}:${DEMO_PORT}"
    fi

    log "Logs: $STT_LOG , $APP_LOG"
    log "Disposable DB: $DB_PATH"
}

case "${1:-}" in
    start)
        check_ollama
        start_stt
        start_app
        ;;
    stop)
        stop_pid_file "$APP_PID_FILE" "demo.natural_conversation.cli" "Memo"
        stop_pid_file "$STT_PID_FILE" "speaches.main:create_app" "STT"
        log "Ollama was not touched by this script"
        ;;
    start-stt)
        start_stt
        ;;
    stop-stt)
        stop_pid_file "$STT_PID_FILE" "speaches.main:create_app" "STT"
        ;;
    start-app)
        check_ollama
        start_app
        ;;
    stop-app)
        stop_pid_file "$APP_PID_FILE" "demo.natural_conversation.cli" "Memo"
        ;;
    status)
        status
        ;;
    restart)
        stop_pid_file "$APP_PID_FILE" "demo.natural_conversation.cli" "Memo"
        stop_pid_file "$STT_PID_FILE" "speaches.main:create_app" "STT"
        check_ollama
        start_stt
        start_app
        ;;
    *)
        cat >&2 <<EOF
usage: $0 {start|stop|restart|status|start-stt|stop-stt|start-app|stop-app}

  start      start Speaches STT (if needed) and Memo on 127.0.0.1:8099
  stop       stop Memo and Speaches; Ollama is never touched
  status     show loopback health for Ollama, STT and Memo
  restart    stop both, then start both again
  start-stt  start only Speaches on 127.0.0.1:8001
  stop-stt   stop only Speaches (started by this script)
  start-app  start only Memo; STT must be started separately
  stop-app   stop only Memo (started by this script)

Ollama must already be running on 127.0.0.1:11434 with qwen2.5:7b-instruct.
EOF
        exit 2
        ;;
esac
