import pytest

from trader import data, sandbox
from trader.agent import MockAgent
from trader.backtest import run_backtest
from trader.journal import Journal
from trader.loop import LoopConfig, ResearchLoop


@pytest.mark.parametrize("code", [
    "import os\nclass AgentStrategy(Strategy): pass",
    "class AgentStrategy(Strategy):\n    def init(self): open('x')",
    "class AgentStrategy(Strategy):\n    def init(self): self.__class__",
    "class Other(Strategy): pass",
])
def test_sandbox_rejects(code):
    with pytest.raises(sandbox.UnsafeCode):
        sandbox.check(code)


def test_runtime_error_is_reported(tmp_path):
    ds = data.load("builtin:GOOG")
    code = "class AgentStrategy(Strategy):\n    def init(self): pass\n    def next(self): 1/0\n"
    r = run_backtest(code, [], ds, tmp_path / "iter_0001", 1, 100_000, 0.001)
    assert not r["ok"] and "ZeroDivisionError" in r["error"]


def test_mock_loop(tmp_path):
    j = Journal(tmp_path)
    ResearchLoop(MockAgent(delay=0), data.load("builtin:GOOG"), j, LoopConfig(iterations=2)).run()
    assert j.state["status"] == "finished"
    assert len(j.state["iterations"]) == 2
    assert (tmp_path / "iter_0001" / "result.json").exists()
    assert j.events_path.read_text().count('"type": "review"') == 2
