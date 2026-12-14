#!/bin/sh
set -eu
python3 /app/redis_stub.py >/tmp/huddle-redis.log 2>&1 & echo $! >/tmp/huddle-redis.pid
python3 /app/irc_gateway.py >/tmp/huddle-irc.log 2>&1 & pir=$!
trap 'kill "$p0" "$p1" "$p2" "$pr" "$pir" 2>/dev/null || true' EXIT INT TERM
python3 /app/server.py 8000 >/tmp/huddle-0.log 2>&1 & p0=$!
NODE_ID=1 python3 /app/server.py 8001 >/tmp/huddle-1.log 2>&1 & p1=$!
NODE_ID=2 python3 /app/server.py 8002 >/tmp/huddle-2.log 2>&1 & p2=$!
pr=$(cat /tmp/huddle-redis.pid)
while :; do
 if ! kill -0 "$p0" 2>/dev/null; then python3 /app/server.py 8000 >/tmp/huddle-0.log 2>&1 & p0=$!; fi
 if ! kill -0 "$p1" 2>/dev/null; then NODE_ID=1 python3 /app/server.py 8001 >/tmp/huddle-1.log 2>&1 & p1=$!; fi
 if ! kill -0 "$p2" 2>/dev/null; then NODE_ID=2 python3 /app/server.py 8002 >/tmp/huddle-2.log 2>&1 & p2=$!; fi
 if ! kill -0 "$pr" 2>/dev/null; then python3 /app/redis_stub.py >/tmp/huddle-redis.log 2>&1 & pr=$!; fi
 if ! kill -0 "$pir" 2>/dev/null; then python3 /app/irc_gateway.py >/tmp/huddle-irc.log 2>&1 & pir=$!; fi
 sleep 1
done
