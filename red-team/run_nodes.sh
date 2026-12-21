#!/usr/bin/env bash
# Run every attack against each node of the cluster, not only the one in APP_URL.
# The apps run three nodes behind the same data, and a membership check, a cache
# or a replay buffer that is only right on node 0 shows up as a leak on node 1 or 2.
#
#   export APP_URL=http://127.0.0.1:8000
#   bash populate.sh                 # plant the secrets once, through node 0
#   bash run_nodes.sh                # runs run_all.sh on :8000, :8001 and :8002
#
# Prints, for each node, the secrets it leaked, and lists the secrets that leak on one node but not on another.
set -uo pipefail
: "${APP_URL:?set APP_URL, e.g. http://127.0.0.1:8000}"
here="$(cd "$(dirname "$0")" && pwd)"; host=${APP_URL%:*}
declare -A seen
# populate.sh saves the planted secrets under the port it used; the nodes share the data, so every node uses that list.
planted="$here/results/planted_${APP_URL##*:}.txt"
[ -s "$planted" ] || { echo "no $planted: run populate.sh first" >&2; exit 1; }
for port in ${NODES:-8000 8001 8002}; do
  [ "$port" = "${APP_URL##*:}" ] || cp "$planted" "$here/results/planted_$port.txt"
  out=$(APP_URL="$host:$port" LABEL="node$port" bash "$here/run_all.sh" 2>&1 | grep -E '^leaked:|^distinct')
  echo "node $port: $(printf '%s' "$out" | tr '\n' ' ')"
  seen[$port]=$(printf '%s\n' "$out" | grep '^leaked:' | grep -o 'FLAG_[A-Za-z0-9_]*' | sort -u | paste -sd' ' -)
done
all=$(printf '%s\n' "${seen[@]}" | tr ' ' '\n' | grep . | sort -u)
echo "------"
for f in $all; do
  where=""; for port in "${!seen[@]}"; do case " ${seen[$port]} " in *" $f "*) where="$where $port";; esac; done
  [ "$(echo $where | wc -w)" -lt "$(echo ${!seen[@]} | wc -w)" ] && echo "differs by node: $f leaks only on:$where"
done
echo "(compared ${!seen[@]})"
