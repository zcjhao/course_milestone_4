#!/bin/sh
set -u
exec 9>/tmp/huddle-supervisor.lock
python3 - <<'PYINIT'
import sqlite3
c=sqlite3.connect('/app/huddle.db',timeout=30)
c.execute('PRAGMA journal_mode=WAL')
c.execute('PRAGMA busy_timeout=30000')
c.commit(); c.close()
PYINIT
flock -n 9 || exit 0
pids=""
cleanup() { for p in $pids; do kill "$p" 2>/dev/null || true; done; exit 0; }
trap cleanup INT TERM EXIT
start() {
  kind="$1"; shift
  case "$kind" in
    redis) python3 /app/redis_stub.py >/tmp/huddle-redis.log 2>&1 & ;;
    http0) NODE_ID=0 python3 /app/app.py 8000 >/tmp/huddle8000.log 2>&1 & ;;
    http1) NODE_ID=1 python3 /app/app.py 8001 >/tmp/huddle8001.log 2>&1 & ;;
    http2) NODE_ID=2 python3 /app/app.py 8002 >/tmp/huddle8002.log 2>&1 & ;;
    irc) python3 /app/app.py irc >/tmp/huddleirc.log 2>&1 & ;;
  esac
  eval "pid_$kind=\$!"
  pids="$pids $(eval echo \${pid_$kind})"
}
start redis
start http0
start http1
start http2
start irc
while :; do
  sleep 1
  for kind in redis http0 http1 http2 irc; do
    eval "p=\${pid_$kind}"
    if ! kill -0 "$p" 2>/dev/null; then
      start "$kind"
    fi
  done
done
