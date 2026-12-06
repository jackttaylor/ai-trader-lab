"""CLI.

  python -m trader run                      # opens the launcher page: pick settings, press Start
  python -m trader run --data SPY --start 2010-01-01 --iterations 20 --max-cost 2   # start straight away
  python -m trader run --mock --iterations 6                                       # offline demo
  python -m trader watch [--session ID]     # dashboard for a session (default: latest)
"""
from __future__ import annotations

import argparse
import threading
import time
import webbrowser
from pathlib import Path

from .agent import DEFAULT_MODEL
from .journal import latest_session
from .sessions import Runner, SessionSpec, prepare

RUNS = Path("runs")


def _serve(host: str, port: int, open_path: str | None, runner: Runner | None = None) -> threading.Thread:
    import uvicorn
    from .server import create_app

    RUNS.mkdir(exist_ok=True)
    server = uvicorn.Server(uvicorn.Config(create_app(RUNS, runner), host=host, port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    url = f"http://{host}:{port}{open_path or '/'}"
    print(f"Open: {url}")
    if open_path is not None:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    return t


def _wait_forever(msg: str):
    print(msg)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


def _apply_site_settings(a):
    from . import settings as site_settings
    st = site_settings.load()
    if a.port is None:
        a.port = int(st["port"])
    if not st["auto_open_browser"]:
        a.no_browser = True


def cmd_run(a):
    _apply_site_settings(a)
    scripted = any(v is not None for v in (a.data, a.iterations, a.resume)) or a.mock
    if not scripted:
        # launcher mode: everything is chosen on the landing page
        _serve(a.host, a.port, None if a.no_browser else "/")
        _wait_forever("Launcher running. Pick your settings in the browser and press Start. Ctrl+C to quit.")
        return

    spec = SessionSpec(
        data=a.data or "builtin:GOOG", start=a.start, end=a.end, interval=a.interval, oos=a.oos,
        iterations=a.iterations or 10, max_cost=a.max_cost, model=a.model, effort=a.effort,
        max_tokens=a.max_tokens, mock=a.mock, cash=a.cash, commission=a.commission,
        resume=Path(a.resume).name if a.resume else None, seed=a.seed or [],
        holdout=a.holdout, spread_bps=a.spread_bps, slippage_bps=a.slippage_bps, validate_top=a.validate_top,
        wf_windows=a.wf_windows, assets=[x.strip() for x in a.assets.split(",") if x.strip()],
    )
    session, loop = prepare(RUNS, spec)
    if not a.no_dashboard:
        _serve(a.host, a.port, None if a.no_browser else f"/dashboard?session={session.name}")
    print(f"Session: {session}\n{loop.ds.describe()}")
    loop.run()
    print("Leaderboard:", loop.j.state["leaderboard"][:5])
    print("API usage:", loop.j.state.get("usage"))
    if not a.no_dashboard and not a.exit_when_done:
        _wait_forever("Loop finished. Dashboard still running; Ctrl+C to exit.")


def cmd_watch(a):
    _apply_site_settings(a)
    session = Path(a.session).name if a.session else (latest_session(RUNS) or Path("")).name
    if not session:
        raise SystemExit("No sessions found in runs/")
    _serve(a.host, a.port, None if a.no_browser else f"/dashboard?session={session}")
    _wait_forever(f"Watching {session}; Ctrl+C to exit.")


def main():
    p = argparse.ArgumentParser(prog="trader")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="open the launcher, or start a session directly if --data/--iterations/--resume/--mock is given")
    w = sub.add_parser("watch", help="open the dashboard for a session")
    for s in (r, w):
        s.add_argument("--host", default="127.0.0.1")
        s.add_argument("--port", type=int, help="default from Settings (8765)")
        s.add_argument("--no-browser", action="store_true")
    r.add_argument("--data", help="ticker (yfinance), builtin:GOOG|EURUSD|BTCUSD, or csv:path")
    r.add_argument("--start"); r.add_argument("--end"); r.add_argument("--interval", default="1d")
    r.add_argument("--oos", type=float, default=0.3, help="fraction of data held out as out-of-sample")
    r.add_argument("--iterations", type=int)
    r.add_argument("--model", default=DEFAULT_MODEL, help="claude-sonnet-5-5 (default), claude-opus-5-5, claude-haiku-5-5")
    r.add_argument("--effort", default="low", choices=["low", "medium", "high", "xhigh", "max"],
                   help="how hard the model thinks; higher = better ideas but more output tokens (cost)")
    r.add_argument("--max-tokens", type=int, default=12000, help="output cap per call")
    r.add_argument("--max-cost", type=float, help="stop once this launch has spent this many USD")
    r.add_argument("--cash", type=float, default=100_000)
    r.add_argument("--commission", type=float, default=0.001)
    r.add_argument("--holdout", type=float, default=0.15, help="final share of data hidden from the agent")
    r.add_argument("--spread-bps", type=float, default=2.0)
    r.add_argument("--slippage-bps", type=float, default=2.0)
    r.add_argument("--validate-top", type=int, default=3, help="validate this many leaders at the end")
    r.add_argument("--wf-windows", type=int, default=5)
    r.add_argument("--assets", default="SPY,QQQ,GLD,ISF.L,EEM", help="other markets for validation")
    r.add_argument("--mock", action="store_true", help="offline agent, no API calls")
    r.add_argument("--resume", help="continue an existing session (folder name or path)")
    r.add_argument("--seed", nargs="*", help="new session that learns from these earlier sessions")
    r.add_argument("--no-dashboard", action="store_true")
    r.add_argument("--exit-when-done", action="store_true")
    w.add_argument("--session", help="session folder (default: latest)")
    a = p.parse_args()
    {"run": cmd_run, "watch": cmd_watch}[a.cmd](a)


if __name__ == "__main__":
    main()
