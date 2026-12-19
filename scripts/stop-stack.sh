#!/usr/bin/env bash
# Stop anything listening on the local FastAPI ports (any bind address), on Windows/Git Bash and Linux.
for port in 8000 8001; do
  if command -v taskkill >/dev/null 2>&1; then
    for pid in $(netstat -ano | grep LISTENING | awk -v p=":${port}" '$2 ~ p"$" {print $5}' | sort -u); do
      taskkill //F //PID "$pid" >/dev/null 2>&1
    done
  else
    fuser -k "${port}/tcp" >/dev/null 2>&1
  fi
done
exit 0
