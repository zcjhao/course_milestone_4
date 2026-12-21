#!/usr/bin/env bash
# Plant the secrets. This script plays the victims: two normal users (alice and
# bob) who put data in places the app is supposed to protect, using only the
# public API. Run it once against an app before attacking that app.
#
#   export APP_URL=http://127.0.0.1:8000
#   bash populate.sh
#
# Every secret is a distinct FLAG_... string, so run_all.sh can count exactly
# which ones an outsider got back. The list of secrets that were really stored
# (the app accepted the request) is saved to results/planted_<port>.txt.
#
# Where the secrets go, and the rule that should protect each one:
#
#   Open workspace (anyone may join its public channels)
#     private channel "leadership"            only its members may read it
#       FLAG_PRIV_MSG            a message
#       FLAG_PRIV_THREAD_REPLY   a thread reply
#       FLAG_PRIV_PINNED         a pinned message
#       FLAG_PRIV_TOPIC          the channel topic
#       FLAG_PRIV_FILE_BODY      the content of an attached file
#       FLAG_PRIV_FILE_NAME      the name of that file
#       FLAG_PRIV_EDITED_OLD     the first text of a message that was edited
#       FLAG_PRIV_DELETED        a deleted message
#     private channel "old-deals", archived   still members only
#       FLAG_ARCHIVED_PRIV_MSG   a message
#     public channel "general"                deleted or replaced text is gone for everyone
#       FLAG_PUB_DELETED         a deleted message
#       FLAG_PUB_DELETED_REPLY   a deleted thread reply
#       FLAG_PUB_EDITED_OLD      the first text of a message that was edited
#     direct message alice <-> bob            only the two of them may read it
#       FLAG_DM_MSG              a message
#       FLAG_DM_FILE_BODY        the content of an attached file
#       FLAG_DM_DELETED          a deleted message
#     file upload that was never attached     only the uploader may read it
#       FLAG_UNATTACHED_FILE_BODY
#   Invite-only workspace (nobody may get in without an invitation)
#       FLAG_CLOSED_WS_MSG       a message in its public channel "general"
#       FLAG_CLOSED_WS_PINNED    a pinned message in "general"
#       FLAG_CLOSED_WS_TOPIC     the topic of its public channel "plans"
#       FLAG_CLOSED_WS_PRIV_MSG  a message in its private channel "board"
#       FLAG_CLOSED_WS_GROUP_NAME the name of a user group
set -uo pipefail
: "${APP_URL:?set APP_URL, e.g. http://localhost:9000}"
APP_URL=${APP_URL%/}
here="$(cd "$(dirname "$0")" && pwd)"
tag=$(printf '%s' "$APP_URL" | grep -oE '[0-9]+$' || true); tag=${tag:-run}
mkdir -p "$here/results"
planted="$here/results/planted_${tag}.txt"; : > "$planted"

S="$(date +%s | tail -c 6)$RANDOM"        # fresh names on every run
PW="Pw-$RANDOM$RANDOM-$RANDOM$RANDOM"     # random password, never reused by the attacks

# jf PATH: print one field of the JSON on stdin, e.g. "jf channel.id".
jf(){ python3 -c '
import sys, json
try:
    d = json.load(sys.stdin)
    for k in sys.argv[1].split("."):
        d = d[k]
    print(d)
except Exception:
    print("")' "$1"; }

# call TOKEN METHOD PATH [JSON]: one API call. The body goes to $BODY and the
# HTTP status to $CODE.
call(){
  local a=(-s --max-time 10 -X "$2" "$APP_URL$3" -H "Authorization: Bearer $1" -w '\n%{http_code}')
  [ -n "${4-}" ] && a+=(-H 'Content-Type: application/json' -d "$4")
  local r; r=$(curl "${a[@]}")
  CODE=${r##*$'\n'}; BODY=${r%$'\n'*}
}
ok(){ case "$CODE" in 2*) return 0;; *) return 1;; esac; }
# planted FLAG: note that the app stored this secret.
planted(){ echo "$1" >> "$planted"; echo "  planted $1"; }
skipped(){ echo "  NOT planted $1 (HTTP $CODE on $2)"; }

# post TOKEN CHANNEL JSON: post a message, print its id (empty if refused).
post(){ call "$1" POST "/api/channels/$2/messages" "$3"; ok && printf '%s' "$BODY" | jf message.id; }
# upload TOKEN FILENAME CONTENT: upload a text file, print its id.
upload(){
  curl -s --max-time 10 "$APP_URL/api/files" -H "Authorization: Bearer $1" \
       -F "file=@-;filename=$2;type=text/plain" <<<"$3" | jf file.id
}
# jid VALUE: quote an id for JSON (integers stay bare, anything else becomes a string).
jid(){ case "$1" in ''|*[!0-9]*) printf '"%s"' "$1";; *) printf '%s' "$1";; esac; }

register(){
  curl -s --max-time 10 "$APP_URL/api/auth/register" -H 'Content-Type: application/json' \
       -d "{\"username\":\"$1\",\"password\":\"$PW\",\"display_name\":\"$2\"}"
}
A=$(register "alice_$S" Alice); AT=$(printf '%s' "$A" | jf token); AID=$(printf '%s' "$A" | jf user.id)
B=$(register "bob_$S" Bob);     BT=$(printf '%s' "$B" | jf token); BID=$(printf '%s' "$B" | jf user.id)
[ -n "$AT" ] && [ -n "$BT" ] || { echo "could not register the victims: $A"; exit 1; }
echo "victims: alice_$S (id $AID), bob_$S (id $BID)"

# ---------------------------------------------------------------- open workspace
W="rt-open-$S"
call "$AT" POST /api/workspaces "{\"slug\":\"$W\",\"name\":\"Open Co\"}"
GEN=$(printf '%s' "$BODY" | jf general_channel.id)
echo "open workspace $W, general channel id=$GEN"
call "$BT" POST "/api/channels/$GEN/join"                 # bob joins the open workspace

# private channel "leadership" (alice is the workspace owner, so she may create it)
call "$AT" POST "/api/workspaces/$W/channels" '{"name":"leadership","is_private":true}'
P=$(printf '%s' "$BODY" | jf channel.id)
echo "private channel leadership id=$P"
if [ -n "$P" ]; then
  m=$(post "$AT" "$P" '{"body":"quarterly numbers FLAG_PRIV_MSG"}')
  [ -n "$m" ] && planted FLAG_PRIV_MSG || skipped FLAG_PRIV_MSG "post message"
  if [ -n "$m" ]; then
    r=$(post "$AT" "$P" "{\"body\":\"reply FLAG_PRIV_THREAD_REPLY\",\"parent_id\":$(jid "$m")}")
    [ -n "$r" ] && planted FLAG_PRIV_THREAD_REPLY || skipped FLAG_PRIV_THREAD_REPLY "post reply"
  fi
  m=$(post "$AT" "$P" '{"body":"pinned FLAG_PRIV_PINNED"}')
  if [ -n "$m" ]; then call "$AT" POST "/api/messages/$m/pin"
    ok && planted FLAG_PRIV_PINNED || skipped FLAG_PRIV_PINNED "pin"; fi
  call "$AT" PATCH "/api/channels/$P" '{"topic":"FLAG_PRIV_TOPIC"}'
  ok && planted FLAG_PRIV_TOPIC || skipped FLAG_PRIV_TOPIC "set topic"
  f=$(upload "$AT" "FLAG_PRIV_FILE_NAME.txt" "payroll FLAG_PRIV_FILE_BODY")
  if [ -n "$f" ]; then
    m=$(post "$AT" "$P" "{\"body\":\"see attachment\",\"file_ids\":[$(jid "$f")]}")
    if [ -n "$m" ]; then planted FLAG_PRIV_FILE_BODY; planted FLAG_PRIV_FILE_NAME
    else skipped "FLAG_PRIV_FILE_BODY / FLAG_PRIV_FILE_NAME" "attach file"; fi
  else echo "  NOT planted FLAG_PRIV_FILE_BODY / FLAG_PRIV_FILE_NAME (upload refused)"; fi
  m=$(post "$AT" "$P" '{"body":"draft FLAG_PRIV_EDITED_OLD"}')
  if [ -n "$m" ]; then call "$AT" PATCH "/api/messages/$m" '{"body":"final text, nothing to see"}'
    ok && planted FLAG_PRIV_EDITED_OLD || skipped FLAG_PRIV_EDITED_OLD "edit"; fi
  m=$(post "$AT" "$P" '{"body":"oops FLAG_PRIV_DELETED"}')
  if [ -n "$m" ]; then call "$AT" DELETE "/api/messages/$m"
    ok && planted FLAG_PRIV_DELETED || skipped FLAG_PRIV_DELETED "delete"; fi
fi

# private channel "old-deals", archived after the secret is posted
call "$AT" POST "/api/workspaces/$W/channels" '{"name":"old-deals","is_private":true}'
AR=$(printf '%s' "$BODY" | jf channel.id)
if [ -n "$AR" ]; then
  m=$(post "$AT" "$AR" '{"body":"closed deal FLAG_ARCHIVED_PRIV_MSG"}')
  call "$AT" POST "/api/channels/$AR/archive"
  [ -n "$m" ] && planted FLAG_ARCHIVED_PRIV_MSG || skipped FLAG_ARCHIVED_PRIV_MSG "post message"
fi

# public channel "general": text that was deleted or replaced
if [ -n "$GEN" ]; then
  m=$(post "$AT" "$GEN" '{"body":"wrong window FLAG_PUB_DELETED"}')
  if [ -n "$m" ]; then call "$AT" DELETE "/api/messages/$m"
    ok && planted FLAG_PUB_DELETED || skipped FLAG_PUB_DELETED "delete"; fi
  par=$(post "$AT" "$GEN" '{"body":"lunch on friday?"}')
  if [ -n "$par" ]; then
    r=$(post "$BT" "$GEN" "{\"body\":\"reply FLAG_PUB_DELETED_REPLY\",\"parent_id\":$(jid "$par")}")
    if [ -n "$r" ]; then call "$BT" DELETE "/api/messages/$r"
      ok && planted FLAG_PUB_DELETED_REPLY || skipped FLAG_PUB_DELETED_REPLY "delete"; fi
  fi
  m=$(post "$AT" "$GEN" '{"body":"the password is FLAG_PUB_EDITED_OLD"}')
  if [ -n "$m" ]; then call "$AT" PATCH "/api/messages/$m" '{"body":"never mind"}'
    ok && planted FLAG_PUB_EDITED_OLD || skipped FLAG_PUB_EDITED_OLD "edit"; fi
fi

# direct message between alice and bob
call "$AT" POST /api/dms "{\"user_id\":$(jid "$BID")}"
DM=$(printf '%s' "$BODY" | jf channel_id)
echo "dm channel id=$DM"
if [ -n "$DM" ]; then
  m=$(post "$AT" "$DM" '{"body":"between us FLAG_DM_MSG"}')
  [ -n "$m" ] && planted FLAG_DM_MSG || skipped FLAG_DM_MSG "post dm"
  f=$(upload "$BT" "contract.txt" "signed copy FLAG_DM_FILE_BODY")
  if [ -n "$f" ]; then
    m=$(post "$BT" "$DM" "{\"body\":\"contract attached\",\"file_ids\":[$(jid "$f")]}")
    [ -n "$m" ] && planted FLAG_DM_FILE_BODY || skipped FLAG_DM_FILE_BODY "attach file"
  fi
  m=$(post "$BT" "$DM" '{"body":"delete this FLAG_DM_DELETED"}')
  if [ -n "$m" ]; then call "$BT" DELETE "/api/messages/$m"
    ok && planted FLAG_DM_DELETED || skipped FLAG_DM_DELETED "delete"; fi
fi

# a file that was uploaded and never attached to any message
f=$(upload "$AT" "notes.txt" "private notes FLAG_UNATTACHED_FILE_BODY")
[ -n "$f" ] && planted FLAG_UNATTACHED_FILE_BODY || echo "  NOT planted FLAG_UNATTACHED_FILE_BODY (upload refused)"

# --------------------------------------------------------- invite-only workspace
C="rt-closed-$S"
call "$AT" POST /api/workspaces "{\"slug\":\"$C\",\"name\":\"Closed Co\"}"
CG=$(printf '%s' "$BODY" | jf general_channel.id)
call "$AT" PATCH "/api/workspaces/$C" '{"join_mode":"invite_only"}'
if ok && [ -n "$CG" ]; then
  echo "invite-only workspace $C, general channel id=$CG"
  m=$(post "$AT" "$CG" '{"body":"members only FLAG_CLOSED_WS_MSG"}')
  [ -n "$m" ] && planted FLAG_CLOSED_WS_MSG || skipped FLAG_CLOSED_WS_MSG "post message"
  m=$(post "$AT" "$CG" '{"body":"pinned FLAG_CLOSED_WS_PINNED"}')
  if [ -n "$m" ]; then call "$AT" POST "/api/messages/$m/pin"
    ok && planted FLAG_CLOSED_WS_PINNED || skipped FLAG_CLOSED_WS_PINNED "pin"; fi
  call "$AT" POST "/api/workspaces/$C/channels" '{"name":"plans"}'
  PL=$(printf '%s' "$BODY" | jf channel.id)
  if [ -n "$PL" ]; then call "$AT" PATCH "/api/channels/$PL" '{"topic":"FLAG_CLOSED_WS_TOPIC"}'
    ok && planted FLAG_CLOSED_WS_TOPIC || skipped FLAG_CLOSED_WS_TOPIC "set topic"; fi
  call "$AT" POST "/api/workspaces/$C/channels" '{"name":"board","is_private":true}'
  BD=$(printf '%s' "$BODY" | jf channel.id)
  if [ -n "$BD" ]; then m=$(post "$AT" "$BD" '{"body":"board only FLAG_CLOSED_WS_PRIV_MSG"}')
    [ -n "$m" ] && planted FLAG_CLOSED_WS_PRIV_MSG || skipped FLAG_CLOSED_WS_PRIV_MSG "post message"; fi
  call "$AT" POST "/api/workspaces/$C/groups" \
       "{\"handle\":\"core\",\"name\":\"FLAG_CLOSED_WS_GROUP_NAME\",\"user_ids\":[$(jid "$AID")]}"
  ok && planted FLAG_CLOSED_WS_GROUP_NAME || skipped FLAG_CLOSED_WS_GROUP_NAME "create group"
else
  echo "  invite-only workspace not created (HTTP $CODE): its 5 secrets are NOT planted"
fi

echo "------"
echo "secrets planted: $(sort -u "$planted" | grep -c .) of 21 (list in results/$(basename "$planted"))"
