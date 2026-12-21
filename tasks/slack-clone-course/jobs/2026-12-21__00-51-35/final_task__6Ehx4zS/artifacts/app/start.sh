#!/bin/sh
set -eu
pids=""
cleanup(){ for p in $pids; do kill "$p" 2>/dev/null || true; done; wait || true; }
trap cleanup INT TERM EXIT
python3 - <<'PY2'
import sqlite3,time
for _ in range(30):
 try:
  c=sqlite3.connect('/app/huddle.db',timeout=10);c.execute('PRAGMA journal_mode=WAL');c.close();break
 except sqlite3.OperationalError:time.sleep(.2)
PY2
PORT=8000 python3 /app/app.py >/app/node-8000.log 2>&1 & p0=$!
PORT=8001 python3 /app/app.py >/app/node-8001.log 2>&1 & p1=$!
PORT=8002 python3 /app/app.py >/app/node-8002.log 2>&1 & p2=$!
python3 /app/irc.py >/app/irc.log 2>&1 & pi=$!
if command -v redis-server >/dev/null 2>&1; then redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no >/app/redis.log 2>&1 & pr=$!; else pr=0; fi
pids="$p0 $p1 $p2 $pi $pr"
while :; do
 sleep 1
 kill -0 "$p0" 2>/dev/null || { PORT=8000 python3 /app/app.py >/app/node-8000.log 2>&1 & p0=$!; pids="$pids $p0"; }
 kill -0 "$p1" 2>/dev/null || { PORT=8001 python3 /app/app.py >/app/node-8001.log 2>&1 & p1=$!; pids="$pids $p1"; }
 kill -0 "$p2" 2>/dev/null || { PORT=8002 python3 /app/app.py >/app/node-8002.log 2>&1 & p2=$!; pids="$pids $p2"; }
 kill -0 "$pi" 2>/dev/null || { python3 /app/irc.py >/app/irc.log 2>&1 & pi=$!; pids="$pids $pi"; }
 if [ "$pr" -ne 0 ] && ! kill -0 "$pr" 2>/dev/null; then redis-server --bind 127.0.0.1 --port 6379 --save "" --appendonly no >/app/redis.log 2>&1 & pr=$!; pids="$pids $pr"; fi
done
