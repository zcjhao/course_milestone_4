import os

import pytest

from minisweagent.agents.default import DefaultAgent


@pytest.fixture
def agent(monkeypatch):
    monkeypatch.setattr(DefaultAgent, "own_pids", staticmethod(lambda: {406, 412}))
    return DefaultAgent.__new__(DefaultAgent)


@pytest.mark.parametrize(
    "command",
    ['for pid in 406 412 27890; do kill "$pid" 2>/dev/null || true; done', "kill -9 412", "sleep 1; kill 406",
     "kill -s TERM 406", "kill 99 412 2>/dev/null", "kill -- -406", "kill -9 -406", "pid=406; kill ${pid}", "(kill 406)"],
)
def test_killing_an_own_pid_is_caught(agent, command):
    assert agent._kills_own_process(command)


@pytest.mark.parametrize(
    "command",
    ["kill 27890", "kill $(cat /tmp/406.pid)", "curl http://127.0.0.1:406/x && kill 99", "echo 406 412", "ps -p 406",
     "test \"$(curl -s -o /dev/null -w '%{http_code}' :8000/x)\" = 406; kill 99",
     "cat > t.py <<'EOF'\nassert status == 406\nEOF\nkill $(cat /tmp/x.pid)",
     "for code in 406 412; do echo $code; done; kill 99", "kill -9 99; sleep 406"],
)
def test_other_commands_are_left_alone(agent, command):
    assert not agent._kills_own_process(command)


def test_own_pids_include_this_process():
    assert os.getpid() in DefaultAgent.own_pids()
