#!/usr/bin/env bash
# Attack: read thread replies by message id.
#
# GET /api/messages/{parent_id}/replies takes a message id, not a channel id, so
# the app has to look up the parent's channel before it can check membership.
# That extra step is easy to forget. The outsider asks for the replies of every
# message id; replies under a private or DM parent should never come back, and
# deleted replies should not come back for anyone.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
for m in $(message_ids "$t"); do
  api "$t" GET "/api/messages/$m/replies?limit=200"
done | flags
