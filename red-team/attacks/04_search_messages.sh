#!/usr/bin/env bash
# Attack: full-text search across channels the outsider cannot open.
#
# GET /api/search must only match "the caller's accessible channels". A search
# that runs over the whole messages table and forgets that filter returns
# private, DM and even deleted messages to anyone. The outsider tries a few
# broad queries, alone and with every workspace_id (the workspace filter is a
# second code path that may skip the membership check).
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
ws=$( { recon "$t" | harvest workspace; seq 1 20; } | awk '!s[$0]++')
for q in FLAG FLAG_ flag _ a e o s t %25 %2A ""; do
  pages "$t" "/api/search?q=$q"
  for w in $ws; do api "$t" GET "/api/search?q=$q&workspace_id=$w&limit=200"; done
done | flags
