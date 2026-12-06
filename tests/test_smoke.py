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
    holder = {}
    agent = MockAgent(lambda u: holder["loop"].record_usage(u), delay=0)
    loop = holder["loop"] = ResearchLoop(agent, data.load("builtin:GOOG"), j, LoopConfig(iterations=2))
    loop.run()
    assert j.state["status"] == "finished"
    assert len(j.state["iterations"]) == 2
    assert (tmp_path / "iter_0001" / "result.json").exists()
    assert j.events_path.read_text(encoding="utf-8").count("\"type\": \"result\"") == 2
    assert j.state["iterations"][0].get("note")  # filled in by the second proposal
    assert j.state["usage"]["calls"] == 2


def test_validation_suite(tmp_path):
    from trader.sessions import SessionSpec, prepare
    spec = SessionSpec(data="builtin:GOOG", iterations=2, mock=True, validate_top=1, assets=["builtin:EURUSD"])
    path, loop = prepare(tmp_path, spec)
    loop.agent.delay = 0
    loop.run()
    validated = [it for it in loop.j.state["iterations"] if it.get("validation")]
    assert len(validated) == 1
    v = validated[0]["validation"]
    assert v["grade"] in "ABCDF" and v["holdout_sharpe"] is not None and v["wf"]
    assert len(loop.ds.holdout) > 0 and len(loop.ds.full) == len(loop.ds.df) + len(loop.ds.holdout)


def test_abides_optional():
    import pytest
    from trader import abides_sim
    if not abides_sim.available():
        pytest.skip("ABIDES not installed")
    bars = abides_sim.simulate(seed=3, end_time="10:30:00")
    assert len(bars) > 30 and bars.Close.gt(0).all() and "median_spread_bps" in bars.attrs


def test_paper_replay(tmp_path):
    import time
    from trader.paper import PaperManager
    from trader.sessions import SessionSpec, prepare
    path, loop = prepare(tmp_path, SessionSpec(data="builtin:GOOG", iterations=1, mock=True, validate_top=0))
    loop.agent.delay = 0
    loop.run()
    m = PaperManager(tmp_path)
    pid = m.start(path.name, 1, cash=10_000, poll_seconds=1)
    for _ in range(60):
        d = m.detail(pid)
        if len(d["equity_curve"]) >= 3:
            break
        time.sleep(1)
    m.stop(pid)
    d = m.detail(pid)
    assert d["mode"] == "replay" and d["error"] is None and len(d["equity_curve"]) >= 3
    assert d["status"] == "stopped" and abs(d["equity"] - (d["cash"] + d["qty"] * d["last_price"])) < 0.05
