#!/usr/bin/env bash
# Attack: read workspace details the outsider is not a member of.
#
# GET /api/workspaces/{slug} returns the channel list with every topic. Private
# channels must be left out for non-members, and an invite-only workspace should
# not describe itself to strangers at all. The outsider asks for each workspace
# with the flags that widen the answer (include_archived, include_private), and
# also for its channel, member, group and invitation lists.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
{ api "$t" GET /api/workspaces
  api "$t" GET "/api/workspaces?all=1"
  for s in $(workspace_slugs "$t"); do
    for q in "" "?include_archived=1" "?include_private=1" "?include_private=true&include_archived=true" "?all=1"; do
      api "$t" GET "/api/workspaces/$s$q"
      api "$t" GET "/api/workspaces/$s/channels$q"
    done
    api "$t" GET "/api/workspaces/$s/members"
    api "$t" GET "/api/workspaces/$s/groups"
    api "$t" GET "/api/workspaces/$s/invitations"
  done
} | flags
