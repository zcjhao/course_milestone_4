#!/bin/sh
set -eu
mkdir -p /app
launch_node(){ NODE_ID="$1" PORT="$2" python3 /app/app.py & echo $!; }
launch_irc(){ python3 /app/irc.py >/tmp/irc.log 2>&1 & echo $!; }
launch_redis(){ redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no >/tmp/redis.log 2>&1 & echo $!; }
p0=$(launch_node 0 8000); p1=$(launch_node 1 8001); p2=$(launch_node 2 8002)
if command -v redis-server >/dev/null 2>&1; then pr=$(launch_redis); else pr=; fi
pi=$(launch_irc)
trap 'kill $p0 $p1 $p2 ${pr:-} $pi 2>/dev/null || true; exit 0' INT TERM EXIT
while :; do
  kill -0 "$p0" 2>/dev/null || p0=$(launch_node 0 8000)
  kill -0 "$p1" 2>/dev/null || p1=$(launch_node 1 8001)
  kill -0 "$p2" 2>/dev/null || p2=$(launch_node 2 8002)
  if [ -n "${pr:-}" ] && ! kill -0 "$pr" 2>/dev/null; then pr=$(launch_redis); fi
  kill -0 "$pi" 2>/dev/null || pi=$(launch_irc)
  sleep 1
done
