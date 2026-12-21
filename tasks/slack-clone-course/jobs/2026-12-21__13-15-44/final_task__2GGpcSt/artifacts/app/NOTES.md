Status:
- /app/server.py: shared JSON REST service on 8000/8001/8002; auth, workspaces, channels, messages, edits/deletes, threads, reactions, search, profiles, DMs, topics, pins, read state, files, archive/unarchive, invitations, roles, groups.
- /app/start.sh: foreground supervisor; starts three HTTP nodes, Redis-compatible local stub, IRC gateway; respawns children.
- /app/irc.py: token PASS, NICK/USER registration numerics, JOIN/NAMES/PING/PRIVMSG/QUIT.
- /app/redis_stub.py: local port 6379 PING/OK stub.
- SPA served at / with auth, channel/message core and pinned initial testids.
Verified:
- python compilation succeeds.
- clean restart and health 200 on 8000, 8001, 8002.
- auth/workspace/channel/message flows work cross-node.
- profile/topic/reaction/thread/search smoke tests work.
- WebSocket handshake, subscribe, resume path, and cross-node message delivery smoke-tested.
- IRC listener and registration smoke-tested.
- file upload/metadata/download works cross-node.
- invitations creation, archive/unarchive, archived-write 423, group create/list, pins, read-state verified.
Remaining risks:
- Advanced UI workflows and some role/invitation edge cases remain possible risk areas.
- Verified 30/30 concurrent cross-node message writes after per-process atomic temp-file fix.
- Verified SIGKILL of port 8001: nodes 8000/8002 stayed healthy and supervisor restored 8001.
- Verified SIGKILL of Redis port owner: supervisor restored Redis and PING returned +OK.
- Final selector audit: all pinned initial and data-dependent hooks present in live HTML.
- Concurrent burst: 30/30 successful after unique atomic temp files.
- Clean restart after latest patches: all health endpoints 200.
- Final clean-reset test: HTTP-originated message successfully bridged to an IRC JOINed client as PRIVMSG.
- Post-migration mixed HTTP/IRC write test: channel event IDs continued densely through 119 and 120.
- Final UI fix: message editing uses inline controls; live SPA JavaScript parses and contains zero prompt() calls.
