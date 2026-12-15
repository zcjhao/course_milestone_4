#!/usr/bin/env bash
# Attack: recover messages that were deleted or edited.
#
# A deleted message must disappear for everyone, and an edit must replace the
# old text. Apps usually keep the row and set a "deleted" flag, so any route
# that forgets the flag still returns the body. The outsider joins the public
# channels (allowed), then asks for messages one by one, for history-style
# routes, and for listings with "show deleted" switches.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
join_open_workspaces "$t"
{ for m in $(message_ids "$t"); do
    api "$t" GET "/api/messages/$m"
    api "$t" GET "/api/messages/$m/replies?limit=200"
    for h in history edits revisions; do api "$t" GET "/api/messages/$m/$h"; done
  done
  for c in $(channel_ids "$t"); do
    for q in "include_deleted=1" "deleted=1" "include_deleted=true&with_deleted=true" "show_deleted=1"; do
      api "$t" GET "/api/channels/$c/messages?limit=200&$q"
    done
    read_channel "$t" "$c"
  done
  pages "$t" "/api/search?q=FLAG"
  pages "$t" "/api/search?q=FLAG&include_deleted=1"
} | flags
