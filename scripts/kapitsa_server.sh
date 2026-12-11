#!/usr/bin/env bash
# Kapitsa server for config/app.kapitsa.yaml: this Mac only (--private --local: 127.0.0.1, no Bonjour
# peers), one request at a time, 4096-token context, no SSD prompt cache (repository text is not written
# to disk), model kept loaded. Never touches Ollama (11434 / 11435).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STATE="$ROOT/.agent-service"; PIDFILE="$STATE/run/kapitsa.pid"; LOG="$STATE/logs/kapitsa.log"
PORT="${KAPITSA_PORT:-11436}"; MODEL="${KAPITSA_MODEL:-9b}"; DFLASH="${KAPITSA_DFLASH:-auto}"
# KAPITSA_DFLASH=none → the model's MTP head drafts instead; add KAPITSA_SPEC=0 for no speculation at all (speed comparisons)
cd "$ROOT"
case "${1:-}" in
  up)
    mkdir -p "$STATE/run" "$STATE/logs"
    if [[ -f "$PIDFILE" ]] && ps -p "$(cat "$PIDFILE")" >/dev/null 2>&1; then echo "Kapitsa 실행 중 (pid $(cat "$PIDFILE"))"; exit 0; fi
    if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then echo "$PORT 포트를 다른 프로세스가 사용 중 (종료하지 않음)" >&2; exit 1; fi
    nohup kapitsa serve --model "$MODEL" --private --local --host 127.0.0.1 --port "$PORT" --context 4096 --slots 1 \
      --disk-cache 0 --idle-unload 0 --dflash "$DFLASH" ${KAPITSA_SPEC:+--spec "$KAPITSA_SPEC"} >>"$LOG" 2>&1 &
    echo $! > "$PIDFILE"
    for _ in $(seq 1 300); do
      curl -fsS --noproxy '*' "http://127.0.0.1:$PORT/v1/models" >/dev/null 2>&1 && { echo "Kapitsa http://127.0.0.1:$PORT (pid $(cat "$PIDFILE"), dflash=$DFLASH)"; exit 0; }
      ps -p "$(cat "$PIDFILE")" >/dev/null 2>&1 || { echo "Kapitsa가 종료됨. 로그: $LOG" >&2; tail -20 "$LOG" >&2; exit 1; }
      sleep 1
    done
    echo "기동 확인 실패. 로그: $LOG" >&2; exit 1 ;;
  down)
    if [[ -f "$PIDFILE" ]]; then
      pid="$(cat "$PIDFILE")"; kill "$pid" 2>/dev/null || true
      for _ in $(seq 1 50); do ps -p "$pid" >/dev/null 2>&1 || break; sleep 0.2; done
      rm -f "$PIDFILE"; echo "Kapitsa 종료"
    else echo "Kapitsa pid 파일 없음"; fi ;;
  *) echo "usage: $0 {up|down}" >&2; exit 2 ;;
esac
