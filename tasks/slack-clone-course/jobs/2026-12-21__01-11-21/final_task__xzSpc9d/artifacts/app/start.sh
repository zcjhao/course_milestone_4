#!/bin/sh
set -eu
run_http() {
  port="$1"
  while :; do
    python3 /app/server.py "$port" &
    pid=$!
    echo "$pid" > "/tmp/huddle${port}.pid"
    wait "$pid" || true
    sleep 1
  done
}
run_redis() {
  if command -v redis-server >/dev/null 2>&1; then
    while :; do
      redis-server --bind 127.0.0.1 --port 6379 --save "" --appendonly no &
      pid=$!
      echo "$pid" > /tmp/huddle-redis.pid
      wait "$pid" || true
      sleep 1
    done
  else
    while :; do sleep 3600; done
  fi
}
run_http 8000 &
run_http 8001 &
run_http 8002 &
run_redis &
exec python3 /app/server.py 6667
