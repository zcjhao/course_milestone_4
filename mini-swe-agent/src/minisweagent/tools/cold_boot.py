"""Cold-boot probe of the submit check: stop the running cluster and start it again from `/app/start.sh`.

The other probes talk to whatever is already running. A cluster that was assembled by hand over many
launches can pass them all while `/app/start.sh`, the only thing the grader runs, cannot bring it up.

Processes are chosen by what they run (a script under /app, `redis-server`) and by the ports they
own, never by matching a whole command line. The calling process and its ancestors are never touched.
"""

import os
import re
import signal
import socket
import json
import secrets
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable

APP_DIR = "/app"
START_SH = "/app/start.sh"
LOG_PATH = "/tmp/cold-boot.log"
PORTS = (8000, 8001, 8002, 6667, 6379)
BOOT_SECONDS = 20
TERM_SECONDS = 3
INTERPRETERS = re.compile(r"(sh|bash|dash|python[\d.]*|node)$")


def read_processes() -> dict[int, tuple[int, list[str], str]]:
    """{pid: (parent pid, argv, cwd)} from /proc."""
    processes = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/cmdline", "rb") as f:
                argv = [a.decode("utf-8", "replace") for a in f.read().split(b"\0") if a]
            with open(f"/proc/{name}/stat", "rb") as f:
                parent = int(f.read().rsplit(b")", 1)[1].split()[1])
            cwd = os.readlink(f"/proc/{name}/cwd")
        except (OSError, ValueError, IndexError):
            continue
        processes[int(name)] = (parent, argv, cwd)
    return processes


def port_owners() -> set[int]:
    try:
        out = subprocess.run(["ss", "-ltnpH"], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.TimeoutExpired):
        return set()
    owners = set()
    for line in out.splitlines():
        fields = line.split()
        if len(fields) > 3 and fields[3].rsplit(":", 1)[-1] in map(str, PORTS):
            owners.update(int(p) for p in re.findall(r"pid=(\d+)", line))
    return owners


def cluster_pids(processes: dict[int, tuple[int, list[str], str]], owners: set[int], me: int) -> set[int]:
    """The processes that make up the running cluster, including the supervisors that would restart it."""
    protected = {1}
    pid = me
    while pid in processes and pid not in protected:
        protected.add(pid)
        pid = processes[pid][0]
    protected.add(me)

    def runs_app(argv: list[str], cwd: str) -> bool:
        if not argv or len(argv) > 6:
            return False
        if os.path.basename(argv[0]).startswith("redis-server"):
            return True
        script = argv[0]
        if INTERPRETERS.search(os.path.basename(script)):
            script = next((a for a in argv[1:] if not a.startswith("-")), "")
        if not ("/" in script or script.endswith((".sh", ".py", ".js"))):
            return False
        script = os.path.normpath(os.path.join(cwd, script))
        return script.startswith(APP_DIR + "/") and os.path.isfile(script)

    found = {p for p, (_, argv, cwd) in processes.items() if runs_app(argv, cwd)} | owners
    # A supervisor started from a heredoc (`python3 -`) has no script path: reach it as a parent.
    for child in list(owners):
        pid = processes.get(child, (0,))[0]
        while pid in processes and pid not in protected:
            _, argv, _ = processes[pid]
            if not argv or not INTERPRETERS.search(os.path.basename(argv[0])):
                break
            found.add(pid)
            pid = processes[pid][0]
    return found - protected


def zombie_pids() -> set[int]:
    zombies = set()
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as f:
                if f.read().rsplit(b")", 1)[1].split()[0] == b"Z":
                    zombies.add(int(name))
        except (OSError, IndexError):
            continue
    return zombies


def remove_stale_pid_files(dead: set[int], directories: tuple[str, ...]) -> list[str]:
    """Delete files whose whole content is the PID of a dead process.

    The agent's container has no init to reap processes, so a killed server stays a zombie and
    `kill -0` in `start.sh` still succeeds on it. A fresh container has neither the zombie nor the file.
    """
    removed = []
    for directory in directories:
        for root, _, names in os.walk(directory):
            for name in names:
                path = os.path.join(root, name)
                # /app is the deliverable: there, only touch files named like PID or lock files.
                if path.startswith(APP_DIR + "/") and not re.search(r"pid|lock", name, re.IGNORECASE):
                    continue
                try:
                    if os.path.islink(path) or not os.path.isfile(path) or not 0 < os.path.getsize(path) <= 16:
                        continue
                    with open(path, "rb") as f:
                        content = f.read().strip()
                    if content.isdigit() and int(content) in dead:
                        os.remove(path)
                        removed.append(path)
                except OSError:
                    continue
    return removed


def signal_all(pids: set[int], signum: int) -> None:
    for p in pids:
        try:
            os.kill(p, signum)
        except OSError:
            pass


def stop_cluster() -> bool:
    """Stop the cluster and wait until its ports are free. False if something keeps restarting it.

    SIGTERM comes first so that the traps in `start.sh` can release their own lock files; whatever is
    still running after a few seconds is SIGKILLed.
    """
    killed = cluster_pids(read_processes(), port_owners(), os.getpid())
    signal_all(killed, signal.SIGTERM)
    until = time.time() + TERM_SECONDS
    while time.time() < until and cluster_pids(read_processes(), port_owners(), os.getpid()):
        time.sleep(0.3)
    for _ in range(10):
        owners = port_owners()
        pids = cluster_pids(read_processes(), owners, os.getpid())
        if not pids and not owners:
            break
        killed |= pids
        signal_all(pids, signal.SIGKILL)
        time.sleep(0.5)
    remove_stale_pid_files(killed | zombie_pids(), ("/tmp", APP_DIR))
    return not port_owners()


def answering(port: int) -> bool:
    """An HTTP node answers /api/health, Redis answers PING, the IRC gateway accepts a connection."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1) as s:
            if port == 6667:
                return True
            s.sendall(b"PING\r\n" if port == 6379 else b"GET /api/health HTTP/1.0\r\nHost: localhost\r\n\r\n")
            return (b"PONG" if port == 6379 else b" 200") in s.recv(64)
    except OSError:
        return False


def log_tail() -> str:
    try:
        with open(LOG_PATH, errors="replace") as f:
            return " / ".join(f.read().split("\n")[-6:]).strip(" /")[-300:]
    except OSError:
        return ""


def call(method: str, path: str, port: int, body=None, token: str | None = None) -> tuple[int, dict]:
    """One JSON request. Returns (status, body); status 0 means no answer."""
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            status, text = r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return 0, {"error": f"{type(e).__name__}: {e}"}
    try:
        js = json.loads(text)
    except ValueError:
        return status, {"text": text[:80]}
    return status, js if isinstance(js, dict) else {}


def check_core(rule: Callable[[str, str, bool, str], bool]) -> None:
    """The basic flow on a freshly started cluster: sign up on each node, log in, post and read across nodes.
    Only behaviour that instruction.md names. It catches an edit made after the last check that breaks the app."""
    area = "Rules: core flow"
    sfx = secrets.token_hex(3)
    # First requests on a cold cluster, as a grader sends them: sign up on one node, repeat the same sign-up on another
    # node (instruction.md: duplicate username -> 409), then log in on every node. An error path that keeps a database
    # transaction open blocks every later write, so the log-ins show it.
    first = f"core_first_{sfx}"
    s, js = call("POST", "/api/auth/register", PORTS[0], {"username": first, "password": "password123"})
    if s == 201:
        d, _ = call("POST", "/api/auth/register", PORTS[1], {"username": first, "password": "password123"})
        rule(area, "the same sign-up repeated on :8001 -> 409", d == 409, f"got {d}")
        for port in (PORTS[2], PORTS[1], PORTS[0]):
            s2, js2 = call("POST", "/api/auth/login", port, {"username": first, "password": "password123"})
            rule(area, f"log in on :{port} right after the 409 -> 200 with a token", s2 == 200 and bool(js2.get("token")),
                 f"got {s2} {js2} (a write blocked after an error response: check that every error path rolls back or "
                 f"closes its database transaction)")
    tokens = {}
    for port in PORTS[:3]:
        s, js = call("POST", "/api/auth/register", port, {"username": f"core_{port}_{sfx}", "password": "password123"})
        tokens[port] = js.get("token")
        rule(area, f"sign up on :{port} -> 201 with a token", s == 201 and bool(js.get("token")), f"got {s} {js}")
    if not tokens.get(PORTS[0]):
        return
    s, js = call("POST", "/api/auth/login", PORTS[1], {"username": f"core_{PORTS[0]}_{sfx}", "password": "password123"})
    rule(area, "log in on another node with the account made on :8000", s == 200 and bool(js.get("token")), f"got {s} {js}")
    s, js = call("POST", "/api/workspaces", PORTS[0], {"slug": f"core-{sfx}", "name": "Core"}, tokens[PORTS[0]])
    general = (js.get("general_channel") or {}).get("id")
    if not rule(area, "create a workspace -> 201 with general_channel", s == 201 and general is not None, f"got {s} {js}"):
        return
    s, js = call("POST", f"/api/channels/{general}/messages", PORTS[1], {"body": "core flow"}, tokens[PORTS[0]])
    mid = (js.get("message") or {}).get("id")
    rule(area, "post a message on :8001 -> 201 with a message id", s == 201 and mid is not None, f"got {s} {js}")
    s, js = call("GET", f"/api/channels/{general}/messages", PORTS[2], None, tokens[PORTS[0]])
    ids = [m.get("id") for m in js.get("messages", []) if isinstance(m, dict)]
    rule(area, "the message is listed on :8002", s == 200 and mid in ids, f"got {s}, ids {ids[:5]}")


def check_cold_boot(rule: Callable[[str, str, bool, str], bool]) -> None:
    """Restart the cluster from /app/start.sh and leave it running for the other probes."""
    area = "Rules: cold boot"
    if not os.path.isdir("/proc"):
        return
    if not os.access(START_SH, os.X_OK):
        rule(
            area,
            "/app/start.sh starts the whole cluster from a stopped state",
            False,
            "it is missing or not executable",
        )
        return
    if not rule(
        area,
        "the old cluster can be stopped",
        stop_cluster(),
        "a process outside /app/start.sh keeps restarting the servers: stop it by its PID",
    ):
        return
    with open(LOG_PATH, "wb") as log:
        boot = subprocess.Popen(
            [START_SH],
            cwd=APP_DIR,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    started, missing = time.time(), list(PORTS)
    while missing and boot.poll() is None and time.time() - started < BOOT_SECONDS:
        time.sleep(0.5)
        missing = [p for p in missing if not answering(p)]
    rule(
        area,
        "/app/start.sh starts the whole cluster from a stopped state",
        not missing,
        f"nothing answers on port(s) {missing} {BOOT_SECONDS}s after a fresh start; start.sh output: {log_tail()!r}",
    )
    time.sleep(1)
    rule(
        area,
        "/app/start.sh stays in the foreground",
        boot.poll() is None,
        f"it exited with code {boot.poll()}; start.sh output: {log_tail()!r}",
    )
    if not missing:
        check_core(rule)


def main() -> None:
    """The boot gate: only the cold-boot rules, for a submit that the full submit check no longer looks at."""

    def rule(area: str, name: str, ok: bool, detail: str = "") -> bool:
        if not ok:
            print(f"WRONG    [{area}] rule: {name} -- {detail}")
        return ok

    check_cold_boot(rule)
    print("cold-boot: done")


if __name__ == "__main__":
    main()
