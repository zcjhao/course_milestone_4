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
import subprocess
import time
from collections.abc import Callable

APP_DIR = "/app"
START_SH = "/app/start.sh"
LOG_PATH = "/tmp/cold-boot.log"
PORTS = (8000, 8001, 8002, 6667, 6379)
BOOT_SECONDS = 20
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


def stop_cluster() -> bool:
    """SIGKILL the cluster and wait until its ports are free. False if something keeps restarting it."""
    killed: set[int] = set()
    for _ in range(10):
        owners = port_owners()
        pids = cluster_pids(read_processes(), owners, os.getpid())
        if not pids and not owners:
            break
        killed |= pids
        for p in pids:
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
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
