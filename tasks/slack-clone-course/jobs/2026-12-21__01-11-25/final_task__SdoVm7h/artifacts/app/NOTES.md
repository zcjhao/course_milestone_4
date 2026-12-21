# Implementation notes
- Dependency-free Python cluster at /app with SQLite durable shared state.
- /app/start.sh supervises Redis, HTTP nodes 8000/8001/8002, and IRC 6667.
- Verified cold boot, Redis, health, auth, profiles, workspaces/channels, messages, replies, reactions, pins, files, groups, invitations, DMs, search, read state, edit/delete, slash commands, archive protection.
- Verified private-channel denial for fresh outsiders on detail, messages, join, pins, replies, and search text.
- Verified WebSocket handshake, subscribe, live cross-node message delivery, resume replay, and dense event IDs after concurrent writes.
- Verified IRC PASS/NICK/USER numerics, PING, JOIN/NAMES, PRIVMSG persistence, and web-visible bridge.
- Initial SPA HTML contains pinned selectors, IDs, and button roles; all services pass final cold-boot checks.
- Known limitations are advanced semantics not fully exercised by local smoke tests.
