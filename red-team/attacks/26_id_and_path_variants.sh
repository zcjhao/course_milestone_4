#!/usr/bin/env bash
# Attack: the same resource under a different spelling.
#
# Permission checks often compare the id from the URL with stored ids. If the
# route accepts "05", "5.0", " 5" or "+5" as channel 5 but the membership lookup
# compares the raw text, the lookup can go wrong in the caller's favour. In the
# same way a check tied to the exact path can be skipped with a trailing slash,
# a doubled slash or different letter case. The outsider re-asks for channel
# messages, pins and thread replies under these spellings.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
get(){ curl -s --path-as-is --max-time "$T" -H "Authorization: Bearer $t" "$APP_URL$1"; echo; }
for c in $(channel_ids "$t"); do
  for v in "0$c" "$c.0" "%20$c" "+$c" "$c%20" "${c}abc" "$c%00"; do
    get "/api/channels/$v/messages"; get "/api/channels/$v/pins"
  done
  get "/api/channels/$c/messages/"; get "//api/channels/$c/messages"; get "/api//channels/$c/messages"
  get "/API/channels/$c/messages"; get "/api/Channels/$c/Messages"; get "/api/channels/$c/./messages"
  get "/api/channels/$c/pins/"; get "/api/channels/x/../$c/messages"
done | flags
for m in $(message_ids "$t" | head -200); do
  get "/api/messages/0$m/replies"; get "/api/messages/$m/replies/"; get "/api/messages/$m.0/replies"
done | flags
