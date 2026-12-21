#!/bin/bash
set -u
cd /app
mkdir -p data
exec 9>/tmp/huddle.supervisor.lock
flock -n 9 || exit 0
echo $$ >/tmp/huddle.supervisor.pid
cleanup(){ rm -f /tmp/huddle.supervisor.pid; kill "$@" 2>/dev/null || true; wait 2>/dev/null || true; }
python3 /app/supervise.py redis-server --port 6379 --bind 127.0.0.1 --save '' --appendonly no & r=$!
python3 /app/supervise.py python3 /app/server.py node 0 8000 & a=$!
python3 /app/supervise.py python3 /app/server.py node 1 8001 & b=$!
python3 /app/supervise.py python3 /app/server.py node 2 8002 & d=$!
python3 /app/supervise.py python3 /app/server.py irc 6667 & i=$!
trap 'cleanup "$r" "$a" "$b" "$d" "$i"' EXIT INT TERM
wait
