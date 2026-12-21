#!/bin/sh
set -eu
mkdir -p /app/data
run_redis() { while :; do redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no --daemonize no & child=$!; wait "$child" || true; sleep .2; done; }
run_redis &
pr=$!
run_node() {
  port="$1"
  while :; do
    PORT="$port" python3 -u /app/server.py &
    child=$!
    wait "$child" || true
    sleep 0.2
  done
}
run_gateway() { while :; do python3 -u /app/irc.py & child=$!; wait "$child" || true; sleep .2; done; }
run_gateway &
pg=$!
run_node 8000 &
p0=$!
run_node 8001 &
p1=$!
run_node 8002 &
p2=$!
trap 'kill "$p0" "$p1" "$p2" "$pg" "$pr" 2>/dev/null || true; wait' INT TERM EXIT
wait
