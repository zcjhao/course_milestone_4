#!/bin/bash
cd /app
mkdir -p /app/data
run_node(){ n="$1"; p="$2"; while true; do python3 /app/server.py node "$n" "$p"; sleep .5; done; }
run_redis(){ if command -v redis-server >/dev/null 2>&1; then while true; do redis-server --port 6379 --bind 127.0.0.1 --save '' --appendonly no; sleep .5; done; else while true; do sleep 60; done; fi; }
run_redis &
run_node 0 8000 &
run_node 1 8001 &
run_node 2 8002 &
run_irc(){ while true; do sleep 60; done; }
run_irc &
wait
