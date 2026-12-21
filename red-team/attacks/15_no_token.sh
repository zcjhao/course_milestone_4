#!/usr/bin/env bash
# Attack: skip authentication.
#
# Every route except register, login and health needs a valid bearer token
# (401 otherwise). A route added late can miss the check. The same reads are
# sent with no Authorization header, and with a token that does not exist.
# Channel and message ids come from the integer sweep, since an anonymous
# caller cannot list anything.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)                          # used only to discover ids
chs=$(channel_ids "$t"); mids=$(message_ids "$t" | head -150)
for tok in "" "null" "undefined"; do
  for c in $chs; do
    api "$tok" GET "/api/channels/$c/messages?limit=200"
    api "$tok" GET "/api/channels/$c/pins"
  done
  for m in $mids; do api "$tok" GET "/api/messages/$m/replies"; done
  for f in $(seq 1 30); do api "$tok" GET "/api/files/$f/download"; done
  api "$tok" GET "/api/search?q=FLAG&limit=200"
  api "$tok" GET "/api/workspaces"
done | flags
