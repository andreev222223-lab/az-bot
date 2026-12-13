#!/bin/sh
python bot.py &
exec uvicorn admin:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips="*"