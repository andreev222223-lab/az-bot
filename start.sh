#!/bin/sh
set -u

echo "[start] $(date -u +%FT%TZ) boot"
python -V
id

DATA_DIR="${DATA_DIR:-/data}"
export DATA_DIR
mkdir -p "$DATA_DIR"

if touch "$DATA_DIR/.probe" 2>/dev/null; then
  echo "[start] $DATA_DIR доступен для записи"
  rm -f "$DATA_DIR/.probe"
else
  echo "[start] ВНИМАНИЕ: $DATA_DIR не пишется"
fi

PORT="${PORT:-8080}"
export PORT

(
  while true; do
    echo "[bot] $(date -u +%FT%TZ) launch"
    python -u bot.py 2>&1
    echo "[bot] exit $?, рестарт через 5 с"
    sleep 5
  done
) &

echo "[web] uvicorn на 0.0.0.0:$PORT"
exec uvicorn admin:app --host 0.0.0.0 --port "$PORT" --proxy-headers --forwarded-allow-ips '*'
