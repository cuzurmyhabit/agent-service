#!/usr/bin/env bash
# Production-style run: built frontend + API on 127.0.0.1:8765 (same origin).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STATE="$ROOT/.agent-service"; PIDFILE="$STATE/run/api.pid"; LOG="$STATE/logs/api.log"
WPID="$STATE/run/worker.pid"; WLOG="$STATE/logs/worker.log"

start_worker() {
  if [[ -f "$WPID" ]] && ps -p "$(cat "$WPID")" >/dev/null 2>&1; then echo "워커 실행 중 (pid $(cat "$WPID"))"; return; fi
  nohup uv run --project backend --frozen python -m agent_service.worker >>"$WLOG" 2>&1 &
  echo $! > "$WPID"; echo "워커 기동 (pid $(cat "$WPID"), 로그 $WLOG)"
}
stop_worker() {
  if [[ -f "$WPID" ]]; then
    local pid; pid="$(cat "$WPID")"
    pkill -P "$pid" 2>/dev/null || true; kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 50); do ps -p "$pid" >/dev/null 2>&1 || break; sleep 0.2; done
    rm -f "$WPID"; echo "워커 종료"
  fi
}
cd "$ROOT"
case "${1:-}" in
  up)
    mkdir -p "$STATE/run" "$STATE/logs"
    start_worker
    if [[ -f "$PIDFILE" ]] && ps -p "$(cat "$PIDFILE")" >/dev/null 2>&1; then echo "API 실행 중 (pid $(cat "$PIDFILE"))"; exit 0; fi
    if lsof -nP -iTCP:8765 -sTCP:LISTEN >/dev/null 2>&1; then echo "8765 포트를 다른 프로세스가 사용 중 (종료하지 않음)" >&2; exit 1; fi
    nohup uv run --project backend --frozen python -m agent_service.api.app >>"$LOG" 2>&1 &
    echo $! > "$PIDFILE"
    for _ in $(seq 1 50); do curl -fsS --noproxy '*' http://127.0.0.1:8765/api/v1/health >/dev/null 2>&1 && { echo "API http://127.0.0.1:8765 (pid $(cat "$PIDFILE"))"; exit 0; }; sleep 0.2; done
    echo "기동 확인 실패. 로그: $LOG" >&2; exit 1 ;;
  down)
    stop_worker
    if [[ -f "$PIDFILE" ]]; then
      pid="$(cat "$PIDFILE")"
      pkill -P "$pid" 2>/dev/null || true; kill "$pid" 2>/dev/null || true
      for _ in $(seq 1 50); do ps -p "$pid" >/dev/null 2>&1 || break; sleep 0.2; done   # wait for a real exit (port released)
      rm -f "$PIDFILE"; echo "API 종료"
    else echo "API pid 파일 없음"; fi ;;
  *) echo "usage: $0 {up|down}" >&2; exit 2 ;;
esac
