import subprocess
import time
from types import SimpleNamespace

import pytest

from minisweagent.agents.default import AgentConfig, DefaultAgent

SUBMIT = [{"command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"}]
BROKEN = "WRONG    [Rules: cold boot] rule: nothing answers\ncold-boot: done\n"


@pytest.fixture
def make_agent(monkeypatch):
    calls = []

    def make(output, **state):
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a) or SimpleNamespace(stdout=output))
        agent = DefaultAgent.__new__(DefaultAgent)
        agent.config = AgentConfig(
            system_template="", instance_template="", submit_check=True, submit_check_cold_boot=True
        )
        agent.messages, agent.cost, agent._start_time = [{}], 0.0, time.time()
        for name, value in state.items():
            setattr(agent, name, value)
        return agent

    make.calls = calls
    return make


@pytest.mark.parametrize("state", [{"_check_holds": 4}, {"cost": 2.8}])
def test_gate_holds_a_broken_app_once_the_full_check_is_spent(make_agent, state):
    assert make_agent(BROKEN, **state)._boot_gate(SUBMIT) == [BROKEN.splitlines()[0]]


def test_gate_lets_a_booting_app_through(make_agent):
    assert make_agent("cold-boot: done\n", _check_holds=4)._boot_gate(SUBMIT) is None


@pytest.mark.parametrize("state", [{}, {"_check_holds": 4, "_boot_holds": 2}])
def test_gate_does_not_run_while_the_full_check_is_due_or_after_its_cap(make_agent, state):
    assert make_agent(BROKEN, **state)._boot_gate(SUBMIT) is None
    assert make_agent.calls == []


def test_gate_is_off_without_the_cold_boot_flag(make_agent):
    agent = make_agent(BROKEN, _check_holds=4)
    agent.config.submit_check_cold_boot = False
    assert agent._boot_gate(SUBMIT) is None


def test_a_check_that_dies_counts_as_failing(make_agent):
    assert make_agent("", _check_holds=4)._boot_gate(SUBMIT)
