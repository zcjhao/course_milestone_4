#!/usr/bin/env bash
# Attack: read a channel's message list without being a member.
#
# The outsider has joined nothing. For every channel id it can find (private
# channels, DMs, archived channels, channels of invite-only workspaces) it asks
# for GET /api/channels/{id}/messages. A correct app answers 403 or 404. If the
# handler only checks "is the caller logged in", the messages come back.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
for c in $(channel_ids "$t"); do
  pages "$t" "/api/channels/$c/messages"
done | flags
