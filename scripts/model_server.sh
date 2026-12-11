#!/usr/bin/env bash
# Project-owned Ollama server on 127.0.0.1:11435. Never touches the user's 11434 server.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STATE="$ROOT/.agent-service"
PIDFILE="$STATE/run/ollama.pid"
LOG="$STATE/logs/ollama.log"
PORT=11435

owner() { lsof -nP -iTCP:$PORT -sTCP:LISTEN 2>/dev/null | awk 'NR>1{print $2}' | sort -u || true; }
ours() { [[ -f "$PIDFILE" ]] && [[ "$(owner)" == "$(cat "$PIDFILE")" ]]; }

up() {
  command -v ollama >/dev/null || { echo "ollama CLI가 없습니다. 설치 후 다시 실행하세요 (자동 설치하지 않음)." >&2; exit 1; }
  if ours; then echo "전용 모델 서버 실행 중 (pid $(cat "$PIDFILE"))"; return; fi
  if [[ -n "$(owner)" ]]; then echo "$PORT 포트를 다른 프로세스가 사용 중: pid $(owner). 종료하지 않습니다." >&2; exit 1; fi
  mkdir -p "$STATE/run" "$STATE/logs" "$STATE/models/ollama"
  OLLAMA_HOST=127.0.0.1:$PORT \
  OLLAMA_MODELS="$STATE/models/ollama" \
  OLLAMA_NUM_PARALLEL=1 \
  OLLAMA_MAX_LOADED_MODELS=1 \
  OLLAMA_CONTEXT_LENGTH=4096 \
  OLLAMA_KEEP_ALIVE=5m \
  OLLAMA_NO_CLOUD=1 \
  OLLAMA_ORIGINS="" \
  HTTPS_PROXY= HTTP_PROXY= ALL_PROXY= \
  nohup ollama serve >>"$LOG" 2>&1 &
  echo $! > "$PIDFILE"
  for _ in $(seq 1 50); do
    if curl -fsS --noproxy '*' "http://127.0.0.1:$PORT/api/version" >/dev/null 2>&1; then
      echo "전용 모델 서버 기동 (pid $(cat "$PIDFILE"), 로그 $LOG)"; return
    fi
    sleep 0.2
  done
  echo "기동 확인 실패. 로그: $LOG" >&2; exit 1
}

down() {
  if [[ ! -f "$PIDFILE" ]]; then echo "전용 모델 서버 pid 파일 없음"; return; fi
  local pid; pid=$(cat "$PIDFILE")
  if ps -p "$pid" -o comm= 2>/dev/null | grep -q ollama; then kill "$pid"; echo "전용 모델 서버 종료 (pid $pid)"; else echo "pid $pid는 ollama가 아니거나 이미 종료됨"; fi
  rm -f "$PIDFILE"
}

status() { if ours; then echo "running pid $(cat "$PIDFILE")"; else echo "not running (port owner: $(owner))"; fi; }

case "${1:-}" in up) up ;; down) down ;; status) status ;; *) echo "usage: $0 {up|down|status}" >&2; exit 2 ;; esac
