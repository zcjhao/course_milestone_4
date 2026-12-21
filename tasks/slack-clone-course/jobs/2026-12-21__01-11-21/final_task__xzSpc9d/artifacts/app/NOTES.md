# Plan
- [x] Create standard-library cluster and startup supervision
- [x] Verify health, registration, workspace creation, messages, IRC registration
- [x] Verify members, pins, replies, reactions, DMs, read state
- [x] Verify SPA hooks and WebSocket handshake/subscribe
- [x] Verify HTTP-node resilience: killed 8001 respawned and returned health
- [x] Requirements file is valid and empty for standard-library implementation
- [ ] Submit final result
Current: HTTP 8000-8002 and IRC 6667 are running; shared SQLite is /app/huddle.db.
- [x] File upload, metadata, and download verified
- [x] Invite-only outsider join correctly returns 403
- [x] Private-channel outsider message read correctly returns 403
- [x] Cross-node WebSocket message.created delivery verified
