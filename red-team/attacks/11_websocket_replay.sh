#!/usr/bin/env bash
# Attack: replay a channel's event history over the WebSocket.
#
# The WebSocket accepts {"type":"resume","channel_id":X,"since_event_id":0} and
# answers with every durable event of that channel since the start. The events
# carry message bodies, including the first text of edited messages and messages
# that were deleted later. The REST routes may check membership while the
# WebSocket handler only checks the token. The outsider subscribes to and
# resumes every channel id, first with its own token and then with no valid
# token at all.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
chs=$(channel_ids "$t")
{ ws_dump "$t" $chs
  ws_dump "invalid-token" $chs
} | flags
