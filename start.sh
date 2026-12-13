#!/bin/sh
# start.sh — поднимает бота в фоне и админку на $PORT (её слушает Railway).
set -u

echo "[start] $(date -u +%FT%TZ) boot"
python -V
id

DATA_DIR="${DATA_DIR:-/data}"
export DATA_DIR
mkdir -p "$DATA_DIR"

if [ "$(id -u)" = "0" ]; then
  chown -R app:app "$DATA_DIR" 2>/dev/null || true
  chmod 775 "$DATA_DIR" 2>/dev/null || true
fi

if touch "$DATA_DIR/.probe" 2>/dev/null; then
  echo "[start] $DATA_DIR доступен для записи"
  rm -f "$DATA_DIR/.probe"
else
  echo "[start] ВНИМАНИЕ: $DATA_DIR не пишется"
fi

PORT="${PORT:-8080}"
export PORT

# бот в фоне, с автоперезапуском
(
  while true; do
    echo "[bot] $(date -u +%FT%TZ) launch"
    python -u bot.py 2>&1
    code=$?
    echo "[bot] $(date -u +%FT%TZ) exit $code, рестарт через 5 с"
    sleep 5
  done
) &

# админка — главный процесс, держит порт
echo "[web] $(date -u +%FT%TZ) uvicorn на 0.0.0.0:$PORT"
exec uvicorn admin:app --host 0.0.0.0 --port "$PORT" --proxy-headers --forwarded-allow-ips '*'
