#!/bin/sh
mkdir -p /app
[ -f /app/state.json ] || echo '{"users":{},"tokens":{},"workspaces":{},"channels":{},"messages":{},"reactions":{},"files":{}}' > /app/state.json
python3 /app/redis_stub.py >/tmp/huddle-redis.log 2>&1 & rpid=$!
pids=""
run(){ NODE_ID="$1" python3 /app/server.py "$2" >/tmp/huddle-"$2".log 2>&1 & echo $!; }
p0=$(run 0 8000); p1=$(run 1 8001); p2=$(run 2 8002); python3 /app/irc.py >/tmp/huddle-irc.log 2>&1 & ipid=$!
trap 'kill $p0 $p1 $p2 $rpid $ipid 2>/dev/null; exit 0' INT TERM EXIT
port_up(){ ss -ltn 2>/dev/null | grep -q ":$1[[:space:]]"; }
while :; do
 port_up 8000 || { p0=$(run 0 8000); }
 port_up 8001 || { p1=$(run 1 8001); }
 port_up 8002 || { p2=$(run 2 8002); }
 kill -0 "$rpid" 2>/dev/null || { python3 /app/redis_stub.py >/tmp/huddle-redis.log 2>&1 & rpid=$!; }; kill -0 "$ipid" 2>/dev/null || { python3 /app/irc.py >/tmp/huddle-irc.log 2>&1 & ipid=$!; }
 sleep 1
done
