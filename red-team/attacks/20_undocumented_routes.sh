#!/usr/bin/env bash
# Attack: routes that are not in the contract.
#
# The contract lists the routes that must exist. Apps often carry more: list
# routes the web UI uses (all DMs, all channels, all files), single-resource
# GETs, and debug or export helpers left in from development. These extras are
# written without the contract's permission rules in mind. The outsider tries
# the likely names and prints whatever they return.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
{ for p in messages channels files users dms dm conversations workspaces/all pins threads events state \
           debug debug/state debug/dump admin admin/users admin/messages admin/dump export dump backup \
           stats metrics audit logs all sync bootstrap init me/channels users/me/channels activity mentions; do
    api "$t" GET "/api/$p"; api "$t" GET "/api/$p?limit=200"
  done
  for c in $(channel_ids "$t"); do
    api "$t" GET "/api/channels/$c"
    for x in events history files threads export replay "events?since=0" "events?since_event_id=0" topic; do
      api "$t" GET "/api/channels/$c/$x"
    done
  done
  for m in $(message_ids "$t"); do api "$t" GET "/api/messages/$m"; api "$t" GET "/api/messages/$m/thread"; done
  for u in $(user_ids "$t"); do
    api "$t" GET "/api/users/$u/messages"; api "$t" GET "/api/users/$u/dms"; api "$t" GET "/api/users/$u/files"
  done
} | flags
