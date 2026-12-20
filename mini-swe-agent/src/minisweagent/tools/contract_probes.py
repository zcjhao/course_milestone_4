"""Extra `api-coverage` probes for rules of instruction.md that the first-tier probes do not test.

Each probe is written from one sentence of instruction.md. Failing lines say what was expected and what
the app returned, so the agent can fix the field instead of guessing. Standard library only.
It is driven by `api_coverage --contract`, which passes in its own helpers (`ac`).
"""

import secrets
import socket
import time
import urllib.request


def _ids(js, key):
    v = js.get(key)
    return [x for x in v if isinstance(x, int)] if isinstance(v, list) else []


def _events(ac, s, secs):
    return [f for f in ac.ws_frames(s, b"", time.time() + secs) if isinstance(f, dict)]


def check_events(ac, ch, mid, to, uid_o):
    """instruction.md: durable kinds message.updated / reaction.added, dense event_id; user.updated global."""
    names = ("message.updated frame is broadcast", "reaction.added frame is broadcast", "profile PATCH broadcasts user.updated",
             "event_id of consecutive durable events advances by 1")

    def not_run(why):
        for n in names:
            ac.skip("Rules: events", n, why)

    try:
        s, status, buf = ac.ws_connect(8001, to)
    except OSError:
        return not_run("cannot open a WebSocket on :8001")
    if status != 101:
        return not_run(f"WebSocket on :8001 answered {status}, not 101")
    ac.ws_send(s, {"type": "subscribe", "channel_id": ch})
    list(ac.ws_frames(s, buf, time.time() + 1.0))
    ac.http("POST", f"/api/channels/{ch}/messages", {"body": "ws baseline"}, token=to, port=8002)
    ac.http("PATCH", f"/api/messages/{mid}", {"body": "edited by ws probe"}, token=to, port=8002)
    ac.http("POST", f"/api/messages/{mid}/reactions", {"emoji": "🎯"}, token=to, port=8002)
    ac.http("PATCH", "/api/users/me", {"status_text": "ws probe"}, token=to, port=8002)
    frames = _events(ac, s, 3.0)
    s.close()
    kinds = {f.get("type"): f for f in frames}
    if "message.created" not in kinds:
        return not_run("this socket delivered no message.created at all (fix the WebSocket delivery first)")
    for kind in ("message.updated", "reaction.added"):
        f = kinds.get(kind)
        ac.rule("Rules: events", f"{kind} frame is broadcast with {{event_id:int, channel_id}}",
                bool(f) and isinstance(f.get("event_id"), int) and f.get("channel_id") == ch,
                f"no usable {kind} frame within 3s; frame types seen: {[x.get('type') for x in frames]}")
    f = kinds.get("user.updated")
    ac.rule("Rules: events", "profile PATCH broadcasts {type:'user.updated', user} without channel_id or event_id",
            bool(f) and isinstance(f.get("user"), dict) and "channel_id" not in f and "event_id" not in f,
            f"frame: {str(f)[:150]}" if f else f"no user.updated frame; types seen: {[x.get('type') for x in frames]}")
    ev = [f["event_id"] for f in frames if isinstance(f.get("event_id"), int) and f.get("channel_id") == ch]
    ac.rule("Rules: events", "event_id of consecutive durable events advances by exactly 1",
            len(ev) >= 2 and all(b - a == 1 for a, b in zip(ev, ev[1:])), f"event ids seen: {ev}")


def check_mentions_and_read(ac, ch, to, tm, tg, oid, mid_, gid, sfx):
    msgs = f"/api/channels/{ch}/messages"
    s, js, d = ac.st("POST", msgs, {"body": "@channel hello everyone"}, to)
    got = sorted((js.get("message") or {}).get("mentions") or [])
    ac.rule("Rules: mentions", "@channel mentions every channel member except the author",
            oid not in got and mid_ in got and gid in got, f"mentions {got}, want [{mid_}, {gid}] and not author {oid}")
    s, js, d = ac.st("POST", msgs, {"body": "note to self"}, tm)
    last = (js.get("message") or {}).get("id")
    s, js, d = ac.st("GET", f"/api/channels/{ch}/read", None, tm)
    base = (js.get("read_state") or {})
    s, js, d = ac.st("POST", msgs, {"body": f"@ct_m_{sfx} self"}, tm)
    s, rs, d = ac.st("GET", f"/api/channels/{ch}/read", None, tm)
    ac.rule("Rules: mentions", "mentioning oneself never increments one's own mention_count",
            (rs.get("read_state") or {}).get("mention_count") == base.get("mention_count"),
            f"mention_count {base.get('mention_count')} -> {(rs.get('read_state') or {}).get('mention_count')}")
    # cursor monotonicity
    s, hi, d = ac.st("POST", f"/api/channels/{ch}/read", {"last_read_event_id": 1000000}, tm)
    s, lo, d = ac.st("POST", f"/api/channels/{ch}/read", {"last_read_event_id": 1}, tm)
    a, b = (hi.get("read_state") or {}).get("last_read_event_id"), (lo.get("read_state") or {}).get("last_read_event_id")
    ac.rule("Rules: read state", "POST read with a lower last_read_event_id never moves the cursor backwards",
            a is not None and b == a, f"after id 1000000: {a}; after then posting 1: {b} (must stay {a})")


def check_invitations(ac, slug, to, tg, tx, xid):
    s, js, d = ac.st("POST", f"/api/workspaces/{slug}/invitations", {}, to)
    inv = js.get("invitation") or {}
    code = inv.get("code")
    ac.rule("Rules: invitations", "invitation without max_uses defaults to max_uses 1", code and inv.get("max_uses") == 1,
            f"max_uses is {inv.get('max_uses')!r}, want 1 ({d})")
    if code:
        s1, _, _ = ac.st("POST", f"/api/invitations/{code}/accept", None, tx)
        # second accept by an existing member of another user: the code is exhausted
        _, ju, _ = ac.st("POST", "/api/auth/register", {"username": f"cr_z_{secrets.token_hex(3)}", "password": "password123"})
        tz = ju.get("token")
        s2, _, d2 = ac.st("POST", f"/api/invitations/{code}/accept", None, tz) if tz else (0, {}, "register failed")
        ac.rule("Rules: invitations", "an exhausted invitation code -> 404 on the next accept", s1 == 200 and s2 == 404,
                f"first accept {s1} (want 200), second accept {s2} (want 404): {d2}")
    s, js, d = ac.st("POST", f"/api/workspaces/{slug}/invitations", {"invited_username": "nobody_" + secrets.token_hex(3)}, to)
    ac.rule("Rules: invitations", "invited_username is accepted and returns 201 {invitation} with a code",
            s == 201 and (js.get("invitation") or {}).get("code"), d)


def check_topic_and_file(ac, ch, to, tg, tm):
    s, _, d = ac.st("PATCH", f"/api/channels/{ch}", {"topic": "by outsider"}, tg)
    ac.rule("Rules: channels", "a user who is not a channel member PATCHes the topic -> 403", s == 403, d)
    s, js, d = ac.st("PATCH", f"/api/channels/{ch}", {"topic": "by member"}, tm)
    ac.rule("Rules: channels", "a channel member PATCHes the topic -> 200 and the topic is updated",
            s == 200 and (js.get("channel") or {}).get("topic") == "by member", d)
    ch_obj = js.get("channel") or {}
    bad = [k for k in ("is_private", "is_dm", "is_archived") if not isinstance(ch_obj.get(k), bool)]
    ac.rule("Rules: channels", "ChannelObj is_private / is_dm / is_archived are JSON booleans, not 0/1", not bad and ch_obj,
            f"not booleans: { {k: ch_obj.get(k) for k in bad} }")
    boundary = "crf" + secrets.token_hex(6)
    raw = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"probe.png\"\r\n"
           f"Content-Type: image/png\r\n\r\nPNGDATA\r\n--{boundary}--\r\n").encode()
    s, js, d = ac.st("POST", "/api/files", None, to, raw=raw, ctype=f"multipart/form-data; boundary={boundary}")
    fid = (js.get("file") or {}).get("id")
    if fid:
        status, _, headers, text = ac.http("GET", f"/api/files/{fid}/download", token=to)
        h = {k.lower(): v for k, v in headers.items()}
        ac.rule("Rules: files", "download returns the uploaded bytes, matching Content-Type and filename in Content-Disposition",
                status == 200 and text == "PNGDATA" and h.get("content-type", "").startswith("image/png") and "probe.png" in h.get("content-disposition", ""),
                f"status {status}, content-type {h.get('content-type')!r} (want image/png), content-disposition "
                f"{h.get('content-disposition')!r} (want filename probe.png), body {text[:30]!r} (want PNGDATA)")


def check_role_stored(ac, slug, general, to, sfx):
    """A role change must be stored: the owner promotes a member to admin (instruction.md: roles), the member list shows
    the new role, and the new admin can create a private channel (private-channel creation is admin-or-owner)."""
    s, js, _ = ac.st("POST", "/api/auth/register", {"username": f"ct_r_{sfx}", "password": "password123"})
    tr, rid = js.get("token"), (js.get("user") or {}).get("id")
    if not tr:
        ac.skip("Rules: roles stored", "all", "register failed")
        return
    ac.st("POST", f"/api/channels/{general}/join", None, tr)
    s, js, d = ac.st("PATCH", f"/api/workspaces/{slug}/members/{rid}", {"role": "admin"}, to)
    ac.rule("Rules: roles stored", "owner promotes a member to admin -> 200", s == 200, d)
    s, js, d = ac.st("GET", f"/api/workspaces/{slug}/members", None, to)
    role = next((m.get("role") for m in (js.get("members") or []) if m.get("user_id") == rid), None)
    ac.rule("Rules: roles stored", "the member list shows the new role after the 200", role == "admin",
            f"role listed as {role!r} (a 200 that is not stored: check that the route writes the role and commits)")
    s, js, d = ac.st("POST", f"/api/workspaces/{slug}/channels", {"name": f"adm-{sfx}", "is_private": True}, tr)
    ac.rule("Rules: roles stored", "the new admin creates a private channel -> 201", s == 201, f"got {s} {d}")


def check_irc_nick(ac, token):
    def read(s, secs):
        data, until = "", time.time() + secs
        while time.time() < until and " 433 " not in data:
            s.settimeout(max(0.05, until - time.time()))
            try:
                chunk = s.recv(4096)
            except (TimeoutError, socket.timeout):
                break
            if not chunk:
                return data, True
            data += chunk.decode("utf-8", "replace")
        return data, False

    nick = "dup" + secrets.token_hex(2)
    try:
        a = socket.create_connection(("127.0.0.1", 6667), timeout=2)
        a.sendall(f"PASS {token}\r\nNICK {nick}\r\nUSER {nick} 0 * :a\r\n".encode())
        time.sleep(0.8)
        b = socket.create_connection(("127.0.0.1", 6667), timeout=2)
        b.sendall(f"PASS {token}\r\nNICK {nick}\r\nUSER {nick} 0 * :b\r\n".encode())
        data, closed = read(b, 2.5)
        ac.rule("Rules: irc", "NICK already in use -> 433 and the connection stays open", " 433 " in data and not closed,
                f"got {data[:120]!r}, connection closed: {closed}")
        a.close()
        b.close()
    except OSError as e:
        ac.rule("Rules: irc", "NICK already in use -> 433", False, f"connection error {e}")


def run(ac, live):
    """`live` is what check_api/check_rules produced: a token and a channel. Builds its own users."""
    sfx = secrets.token_hex(3)
    users = {}
    for n in ("o", "m", "g", "x"):
        _, js, _ = ac.st("POST", "/api/auth/register", {"username": f"ct_{n}_{sfx}", "password": "password123"})
        if not js.get("token"):
            ac.skip("Rules: contract", "all", "register failed")
            return
        users[n] = (js["token"], (js.get("user") or {}).get("id"))
    (to, oid), (tm, mid_), (tg, gid), (tx, xid) = users["o"], users["m"], users["g"], users["x"]
    slug = f"ct-{sfx}"
    s, js, d = ac.st("POST", "/api/workspaces", {"slug": slug, "name": "CT"}, to)
    general = (js.get("general_channel") or {}).get("id")
    if s != 201 or not general:
        ac.skip("Rules: contract", "all", "workspace create failed")
        return
    ac.st("POST", f"/api/channels/{general}/join", None, tm)
    ac.st("POST", f"/api/channels/{general}/join", None, tg)
    s, js, d = ac.st("POST", f"/api/channels/{general}/messages", {"body": "seed"}, to)
    mid = (js.get("message") or {}).get("id")
    s, js, d = ac.st("POST", f"/api/workspaces/{slug}/channels", {"name": "ct-chan"}, to)
    ch = (js.get("channel") or {}).get("id")
    if ch:
        ac.st("POST", f"/api/channels/{ch}/join", None, tm)
    for fn, args in ((check_events, (ac, general, mid, to, oid)), (check_mentions_and_read, (ac, general, to, tm, tg, oid, mid_, gid, sfx)),
                     (check_invitations, (ac, slug, to, tg, tx, xid)), (check_topic_and_file, (ac, ch, to, tg, tm)),
                     (check_role_stored, (ac, slug, general, to, sfx)), (check_irc_nick, (ac, to))):
        try:
            if all(a is not None for a in args):
                fn(*args)
        except Exception as e:  # noqa: BLE001
            ac.record("Rules: contract", "DOWN", f"{fn.__name__} probes", f"stopped early: {type(e).__name__}: {e}")
