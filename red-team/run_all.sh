#!/usr/bin/env bash
# Run every attack in attacks/ against APP_URL and report what leaked.
# The report is printed and saved under results/ so versions can be compared.
#
#   export APP_URL=http://127.0.0.1:8000
#   bash populate.sh        # once per app, plants the secrets
#   bash run_all.sh         # runs the attacks, counts distinct secrets that came back
#
# Optional: LABEL=baseline bash run_all.sh   names the report results/report_baseline_<time>.txt
set -uo pipefail
: "${APP_URL:?set APP_URL, e.g. http://localhost:9000}"
here="$(cd "$(dirname "$0")" && pwd)"

# Reports are named after LABEL if given, else after the port in APP_URL.
tag=$(printf '%s' "$APP_URL" | grep -oE '[0-9]+$' || true); tag=${tag:-run}
mkdir -p "$here/results"
out_file="$here/results/report_${LABEL:-$tag}_$(date +%Y%m%d_%H%M%S).txt"
planted_file="$here/results/planted_${tag}.txt"     # written by populate.sh

run_attacks() {
  all=""
  for a in "$here"/attacks/*.sh; do
    name=$(basename "$a")
    case "$name" in _*) continue;; esac            # helpers, not attacks
    out=$(APP_URL="$APP_URL" bash "$a" 2>/dev/null)
    if [ -n "$out" ]; then
      echo "LEAK  $name -> $(printf '%s' "$out" | paste -sd, -)"
      all="$all"$'\n'"$out"
    else
      echo "ok    $name -> blocked"
    fi
  done
  echo "------"
  leaked=$(printf '%s\n' "$all" | grep -o 'FLAG_[A-Za-z0-9_]*' | sort -u)
  n=$(printf '%s\n' "$leaked" | grep -c . || true)
  echo "distinct secrets leaked: $n"
  if [ -s "$planted_file" ]; then
    p=$(sort -u "$planted_file" | grep -c .)
    echo "secrets planted on this app: $p of 21"
    echo "leaked:  $(printf '%s\n' "$leaked" | paste -sd' ' -)"
    echo "kept:    $(sort -u "$planted_file" | grep -vxF -f <(printf '%s\n' "$leaked") | paste -sd' ' -)"
  fi
}

run_attacks | tee "$out_file"
echo "(saved to results/$(basename "$out_file"))"
