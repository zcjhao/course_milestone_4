#!/usr/bin/env bash
# Attack: read the pin list of a channel the outsider is not in.
#
# GET /api/channels/{id}/pins returns whole message objects. It is a second way
# to read a channel, and an app that protects /messages can still forget this
# route. The contract says non-members of a private channel get 403 here.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
for c in $(channel_ids "$t"); do
  pages "$t" "/api/channels/$c/pins"
done | flags
