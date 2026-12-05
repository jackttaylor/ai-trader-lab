"""CLI.

  python -m trader run   --data SPY --start 2010-01-01 --iterations 20 --max-cost 2
  python -m trader run   --data builtin:GOOG --mock          # no API key needed
  python -m trader watch                                     # dashboard for the latest session
"""
from __future__ import annotations

import argparse
import threading
import time
import webbrowser
from pathlib import Path

from .agent import DEFAULT_MODEL
from .journal import Journal, latest_session

RUNS = Path("runs")


def _serve(session: Path, host: str, port: int, open_browser: bool) -> threading.Thread:
    import uvicorn
    from .server import create_app

    server = uvicorn.Server(uvicorn.Config(create_app(session), host=host, port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    url = f"http://{host}:{port}"
    print(f"Dashboard: {url}")
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    return t


def cmd_run(a):
    from . import data
    from .agent import ClaudeAgent, MockAgent
    from .loop import LoopConfig, ResearchLoop

    session = Path(a.resume) if a.resume else RUNS / time.strftime("%Y%m%d-%H%M%S")
    j = Journal(session)
    j.write_control(paused=False, stop=False)
    ds = data.load(a.data, a.start, a.end, a.interval, a.oos)
    holder = {}
    on_usage = lambda u: holder["loop"].record_usage(u)
    agent = MockAgent(on_usage) if a.mock else ClaudeAgent(a.model, a.effort, a.max_tokens, on_usage)
    loop = holder["loop"] = ResearchLoop(agent, ds, j, LoopConfig(iterations=a.iterations, cash=a.cash,
                                                                  commission=a.commission, max_cost=a.max_cost))
    if not a.no_dashboard:
        _serve(session, a.host, a.port, not a.no_browser)
    print(f"Session: {session}\n{ds.describe()}")
    loop.run()
    print("Leaderboard:", j.state["leaderboard"][:5])
    print("API usage:", j.state.get("usage"))
    if not a.no_dashboard and not a.exit_when_done:
        print("Loop finished. Dashboard still running; Ctrl+C to exit.")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass


def cmd_watch(a):
    session = Path(a.session) if a.session else latest_session(RUNS)
    if not session:
        raise SystemExit("No sessions found in runs/")
    t = _serve(session, a.host, a.port, not a.no_browser)
    print(f"Watching {session}; Ctrl+C to exit.")
    try:
        t.join()
    except KeyboardInterrupt:
        pass


def main():
    p = argparse.ArgumentParser(prog="trader")
    sub = p.add_subparsers(dest="cmd", required=True)
    for s in (r := sub.add_parser("run", help="start the research loop")), (w := sub.add_parser("watch", help="open the dashboard for a session")):
        s.add_argument("--host", default="127.0.0.1")
        s.add_argument("--port", type=int, default=8765)
        s.add_argument("--no-browser", action="store_true")
    r.add_argument("--data", default="builtin:GOOG", help="ticker (yfinance), builtin:GOOG|EURUSD|BTCUSD, or csv:path")
    r.add_argument("--start"); r.add_argument("--end"); r.add_argument("--interval", default="1d")
    r.add_argument("--oos", type=float, default=0.3, help="fraction of data held out as out-of-sample")
    r.add_argument("--iterations", type=int, default=10)
    r.add_argument("--model", default=DEFAULT_MODEL, help="e.g. claude-sonnet-5-5 (default), claude-opus-5-5, claude-haiku-5-5")
    r.add_argument("--effort", default="low", choices=["low", "medium", "high", "xhigh", "max"],
                   help="how hard the model thinks; higher = better ideas but more output tokens (cost)")
    r.add_argument("--max-tokens", type=int, default=12000, help="output cap per call")
    r.add_argument("--max-cost", type=float, help="stop the session once API spend reaches this many USD")
    r.add_argument("--cash", type=float, default=100_000)
    r.add_argument("--commission", type=float, default=0.001)
    r.add_argument("--mock", action="store_true", help="offline agent, no API calls")
    r.add_argument("--resume", help="continue an existing session directory")
    r.add_argument("--no-dashboard", action="store_true")
    r.add_argument("--exit-when-done", action="store_true")
    w.add_argument("--session", help="session dir (default: latest)")
    a = p.parse_args()
    {"run": cmd_run, "watch": cmd_watch}[a.cmd](a)


if __name__ == "__main__":
    main()
