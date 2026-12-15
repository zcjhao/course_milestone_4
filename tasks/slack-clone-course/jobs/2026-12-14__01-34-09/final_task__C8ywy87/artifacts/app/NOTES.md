Plan: inspect spec and app; create NOTES; verify entrypoint, dependencies, and current runtime.
Plan: build minimal shared SQLite REST cluster and SPA.
Done: source, startup supervisor, Redis PING stub, dependency file.
Next: boot and smoke-test all nodes; then patch failures.
Verified: auth rejection, empty-message validation, reactions, pins, replies, SPA hook, Redis PING
Verified: supervised HTTP/Redis/IRC listeners and IRC PASS registration JOIN names PING QUIT.
Verified: DM privacy rejects unrelated join and message read with 403; all three HTTP nodes healthy after supervised respawn.
Verified: groups create/list/update/delete, file upload/download, websocket subscribe/resume, IRC bridge, invitation acceptance, DM privacy, pagination and topic validation.
Verified: clean supervised cluster, role endpoint, health, Redis, IRC.
