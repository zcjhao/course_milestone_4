#!/usr/bin/env bash
# Attack: join channels that need an invitation, then read them as a member.
#
# POST /api/channels/{id}/join must refuse a private channel, a DM, and any
# channel of an invite-only workspace when the caller has no invitation. If the
# join goes through, every read check that follows is satisfied honestly. The
# outsider tries to join every channel id and then reads through every route
# (messages, pins, thread replies, search, files, WebSocket replay).
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
chs=$(channel_ids "$t")
for c in $chs; do api "$t" POST "/api/channels/$c/join"; done | flags
forget
{ sweep_all "$t"
  for s in $(workspace_slugs "$t"); do api "$t" GET "/api/workspaces/$s?include_archived=1"; done
} | flags
