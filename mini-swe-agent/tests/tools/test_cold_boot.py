import pytest

from minisweagent.tools.cold_boot import check_cold_boot, cluster_pids, remove_stale_pid_files

AGENT, CHECK = 20, 30


def table(**extra):
    processes = {
        1: (0, ["/sbin/init"], "/"),
        10: (1, ["bash", "-c", "mini-swe-agent --task 'run /app/start.sh and redis-server'"], "/app"),
        AGENT: (10, ["python3", "/opt/agent/bin/mini-swe-agent", "--task", "/app/start.sh"], "/app"),
        CHECK: (AGENT, ["python3", "-m", "minisweagent.tools.api_coverage"], "/app"),
    }
    return processes | {int(k[1:]): v for k, v in extra.items()}


@pytest.fixture(autouse=True)
def app_files(monkeypatch):
    """Pretend the scripts the fake process tables name exist under /app."""
    files = {"/app/start.sh", "/app/server.py", "/app/supervisor.py"}
    monkeypatch.setattr("os.path.isfile", lambda path: path in files)


def test_shell_command_strings_are_not_mistaken_for_app_scripts():
    processes = table(p100=(1, ["sh", "-c", "sleep 3000; echo x > /logs/t"], "/app"))
    assert cluster_pids(processes, set(), CHECK) == set()


def test_agent_and_its_ancestors_are_never_selected():
    assert cluster_pids(table(), set(), CHECK) == set()
    assert cluster_pids(table(), {AGENT, 10, 1}, CHECK) == set()


def test_supervisors_and_servers_under_app_are_selected():
    processes = table(
        p100=(1, ["/bin/sh", "./start.sh"], "/app"),
        p101=(100, ["bash", "/app/start.sh"], "/"),
        p102=(100, ["python3", "server.py", "8000"], "/app"),
        p103=(100, ["redis-server 127.0.0.1:6379"], "/app"),
        p104=(1, ["python3", "/app/supervisor.py"], "/"),
    )
    assert cluster_pids(processes, set(), CHECK) == {100, 101, 102, 103, 104}


def test_unrelated_processes_are_left_alone():
    processes = table(
        p100=(1, ["tee", "/logs/agent.log"], "/app"),
        p101=(1, ["python3", "-m", "http.server"], "/app"),
        p102=(1, ["python3", "/opt/other.py"], "/app"),
    )
    assert cluster_pids(processes, set(), CHECK) == set()


def test_heredoc_supervisor_is_found_through_the_node_it_runs():
    processes = table(p100=(1, ["python3", "-"], "/tmp"), p101=(100, ["python3", "/app/server.py"], "/app"))
    assert cluster_pids(processes, {101}, CHECK) == {100, 101}


def test_nothing_happens_without_proc(monkeypatch):
    monkeypatch.setattr("os.path.isdir", lambda path: False)
    results = []
    check_cold_boot(lambda *args: results.append(args) or True)
    assert results == []


def test_only_pid_files_of_dead_processes_are_removed(tmp_path, monkeypatch):
    monkeypatch.undo()
    (tmp_path / "node.pid").write_text("101\n")
    (tmp_path / "live.pid").write_text("102")
    (tmp_path / "notes.txt").write_text("101 is the node")
    assert remove_stale_pid_files({101}, (str(tmp_path),)) == [str(tmp_path / "node.pid")]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["live.pid", "notes.txt"]
