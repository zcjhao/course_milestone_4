Plan: self-contained Python Slack-like service with shared SQLite.
Verified: auth/register/login/me; health on 8000/8001/8002; workspace/channel creation and joins; messages, replies, reactions, pins, pagination, search, read state; profile timezone validation; groups/invitations; SPA pinned selectors; IRC PASS/registration/JOIN/NAMES; supervisor and Redis startup.
Recent fixes: quoted SPA attributes, single supervisor lock, IRC per-client DB, file/message attachment relation, private/DM access, WebSocket polling, repaired msg serializer and message-create return indentation.
Current cluster is started by /app/start.sh with one Redis, three HTTP nodes, and IRC. Last smoke: register/workspace/message/list/read all succeeded (201/200).
