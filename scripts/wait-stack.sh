#!/usr/bin/env bash
# Wait until both FastAPI processes (8000, 8001) report healthy. Usage: scripts/wait-stack.sh [timeout_seconds]
timeout="${1:-60}"
for _ in $(seq 1 "$timeout"); do
  if curl -s -m 2 http://127.0.0.1:8000/api/health | grep -q '"status":"ok"' &&
     curl -s -m 2 http://127.0.0.1:8001/api/health | grep -q '"status":"ok"'; then
    echo "stack healthy"
    exit 0
  fi
  sleep 1
done
echo "stack NOT healthy after ${timeout}s" >&2
exit 1
