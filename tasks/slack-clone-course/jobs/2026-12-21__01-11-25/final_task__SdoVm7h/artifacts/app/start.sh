#!/bin/sh
set -eu
mkdir -p /app/data
start_redis() {
  redis-server --bind 127.0.0.1 --port 6379 --dir /app/data --dbfilename redis.rdb --appendonly no --daemonize yes
  r=$(ss -ltnp 2>/dev/null | awk '/127\.0\.0\.1:6379/{match($0,/pid=[0-9]+/); if(RLENGTH) print substr($0,RSTART+4,RLENGTH-4)}' | head -n1)
  [ -n "${r:-}" ] && echo "$r" > /app/data/redis.pid
}
start_irc() { python3 /app/irc.py >>/app/data/irc.log 2>&1 & echo $! >/app/data/irc.pid; }
start_node() {
  i="$1"; PORT=$((8000+i)) NODE_ID="$i" python3 /app/server.py >>"/app/data/node$i.log" 2>&1 &
  echo $! >"/app/data/node$i.pid"
}
[ -f /app/data/redis.pid ] && kill "$(cat /app/data/redis.pid)" 2>/dev/null || true
start_redis
[ -f /app/data/irc.pid ] && kill "$(cat /app/data/irc.pid)" 2>/dev/null || true
start_irc
for i in 0 1 2; do start_node "$i"; done
trap '[ -f /app/data/irc.pid ] && kill "$(cat /app/data/irc.pid)" 2>/dev/null || true; for i in 0 1 2; do [ -f /app/data/node$i.pid ] && kill "$(cat /app/data/node$i.pid)" 2>/dev/null || true; done; [ -f /app/data/redis.pid ] && kill "$(cat /app/data/redis.pid)" 2>/dev/null || true; exit 0' INT TERM EXIT
while :; do
  sleep 1
  if ! kill -0 "$(cat /app/data/irc.pid)" 2>/dev/null; then start_irc; fi
  if ! ss -ltn 2>/dev/null | grep -q '127.0.0.1:6379'; then start_redis; fi
  for i in 0 1 2; do
    if ! kill -0 "$(cat /app/data/node$i.pid)" 2>/dev/null; then start_node "$i"; fi
  done
done
