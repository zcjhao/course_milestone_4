#!/bin/sh
set -eu
mkdir -p /app/data
start_redis() {
  NODE_ID= redis= python3 /app/server.py --redis >/tmp/huddle-redis.log 2>&1 &
  echo $! >/tmp/huddle-redis.pid
}
start_irc() {
  python3 /app/server.py --irc >/tmp/huddle-irc.log 2>&1 &
  echo $! >/tmp/huddle-irc.pid
}
start_http() {
  p="$1"
  NODE_ID=$((p-8000)) PORT="$p" python3 /app/server.py >/tmp/huddle-$p.log 2>&1 &
  echo $! >/tmp/huddle-$p.pid
}
start_redis
start_irc
for p in 8000 8001 8002; do start_http "$p"; done
cleanup() {
  for f in /tmp/huddle-redis.pid /tmp/huddle-irc.pid /tmp/huddle-8000.pid /tmp/huddle-8001.pid /tmp/huddle-8002.pid; do
    if [ -f "$f" ]; then kill "$(cat "$f")" 2>/dev/null || true; fi
  done
  exit 0
}
trap cleanup INT TERM EXIT
while :; do
  if [ ! -s /tmp/huddle-redis.pid ] || ! kill -0 "$(cat /tmp/huddle-redis.pid)" 2>/dev/null; then start_redis; fi
  if [ ! -s /tmp/huddle-irc.pid ] || ! kill -0 "$(cat /tmp/huddle-irc.pid)" 2>/dev/null; then start_irc; fi
  for p in 8000 8001 8002; do
    f=/tmp/huddle-$p.pid
    if [ ! -s "$f" ] || ! kill -0 "$(cat "$f")" 2>/dev/null; then start_http "$p"; fi
  done
  sleep 1
done
