# AI Trader Lab

An autonomous research loop where Claude invents trading strategies, backtests them,
writes up the results, learns from them, and tries again. A live dashboard
(iOS graphite + OSINT console style) lets you watch every step as it happens. Other looks: add `?theme=glass`, `?theme=field` or `?theme=osint` to the URL.

![dashboard](docs/dashboard.png)

## The loop

```
          ┌──────────────────────────────────────────────────────────┐
          ▼                                                          │
  1. PROPOSE   one Claude call: reads a compact numeric table of past │
               runs + lessons + your hints, judges the last run in    │
               one sentence, writes the next hypothesis + code        │
  2. TEST      sandbox check → subprocess → optimise on in-sample     │
               (first 70%) → freeze params → run on out-of-sample     │
  3. REPORT    metrics + numeric verdict + QuantStats tear sheet ─────┘
```

Everything is written to `runs/<session>/` (`state.json`, `events.jsonl`, one folder per
iteration with `strategy.py`, `result.json`, `report.html`, `review.json`), so you can
inspect it with or without the dashboard.

## Settings

Open **⚙ SETTINGS** from the launcher or dashboard header (or http://127.0.0.1:8765/settings) to change the
theme (Graphite, Glass, Field light, OSINT), density, text size, clock (local/UTC), chart options
(trade-marker labels, log price scale, buy & hold line, follow new runs), auto-open browser, port, and the
defaults the launcher form starts with. They're saved to `settings.json` in the folder you run from.

## Dashboard

| Panel | What you see |
|---|---|
| S-01 Now | One short paragraph: what's happening right now and the strategy under test |
| S-02 Run log | One compact entry per run: OOS/IS Sharpe, return vs buy & hold, drawdown, trades, verdict, cost, Claude's one-line note |
| S-03 Operator uplink | Send guidance that's injected into the next proposal |
| S-04 Target | Candles + trade markers (TradingView Lightweight Charts), equity vs buy & hold with the out-of-sample split, metrics, report, code, trades, QuantStats tear sheet |
| S-05 Experiment log | Every iteration with verdict and out-of-sample stats; click to inspect |
| S-06 Knowledge base | Lessons the agent has accumulated |

Header controls pause, resume or stop the loop between steps.

## Quick start

### Windows (Command Prompt)

```bat
cd C:\Users\<you>\Documents\Projects\ai-trader-lab
py -m venv .venv
.venv\Scripts\activate.bat
pip install -r requirements.txt

rem Credentials: either sign in with the Anthropic CLI ...
ant auth login
rem ... or set an API key for this window (use setx to make it permanent, then open a new window)
set ANTHROPIC_API_KEY=sk-ant-...

python -m trader run --mock --iterations 6
python -m trader run --data SPY --start 2005-01-01 --iterations 20 --max-cost 2
```

### Windows (PowerShell)

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1      # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -r requirements.txt
$env:ANTHROPIC_API_KEY = "sk-ant-..."   # or: ant auth login
python -m trader run --data SPY --start 2005-01-01 --iterations 20 --max-cost 2
```

### macOS / Linux

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
ant auth login            # or: export ANTHROPIC_API_KEY=...
python -m trader run --data SPY --start 2005-01-01 --iterations 20 --max-cost 2
```

### Commands

```bash
# Launcher page (recommended)
python -m trader run

# Scripted: passing --data/--iterations/--resume/--mock starts straight away
python -m trader run --data SPY --iterations 20 --seed 20261205-232044   # build on an earlier session

# Offline demo, no API calls: cycles canned strategies to exercise the pipeline
python -m trader run --mock --iterations 6

# Real run on SPY daily data (downloaded via yfinance, cached in data_cache/)
python -m trader run --data SPY --start 2005-01-01 --iterations 20 --max-cost 2

# Re-open the dashboard for the latest (or any) session
python -m trader watch [--session runs/20261205-223624]
```

Python 3.10+ is required. On Windows the parameter optimiser runs on threads instead of
processes (a backtesting.py limitation), so optimisation is a little slower there.

The dashboard opens at http://127.0.0.1:8765.

## Cost control

Each iteration is **one** API call. Most of the cost is output tokens (the model's hidden
thinking + the strategy code), so the defaults keep both small:

- `--model claude-sonnet-5-5` (default; $2/$10 per M tokens). Use `--model claude-opus-5-5` for harder research (2x price).
- `--effort low` (default). Raise to `medium`/`high` for more careful ideas at higher cost.
- `--max-cost 2` stops the session once it has spent $2. The header shows live spend; the run log and history show cost per run.
- `--max-tokens 12000` caps output per call. The system prompt is cached, and past runs are sent as a short numeric table.

Useful flags: `--data builtin:GOOG|builtin:EURUSD|csv:path|TICKER`,
`--interval 1h`, `--oos 0.3`, `--commission 0.001`, `--resume runs/<session>`.

## How "good" is judged

- Parameters are only ever fitted on the in-sample segment. The out-of-sample segment is never seen during optimisation.
- The leaderboard ranks by **out-of-sample Sharpe**, and strategies with fewer than 8 OOS trades are left unranked.
- Claude is told to compare against buy & hold and to flag a large IS/OOS gap as overfitting.
- Running many iterations on the same OOS window is still a form of selection bias. Before trusting a winner, re-test it on a fresh period or another asset (see PLAN.md).

## Safety notes

- Strategy code is written by the model. It's checked against an import/name allowlist and run in a
  separate process with a timeout and memory cap. This is a guard rail, **not** a hard security boundary,
  so run the lab in a VM/container if that matters to you.
- This is a research tool. Nothing here places live orders, and none of it is investment advice.

## Layout

```
trader/
  agent.py            Claude call (structured output, cost tracking) + MockAgent
  loop.py             propose → test → report → learn loop, context building
  backtest.py         sandbox check, subprocess launch, scoring
  backtest_worker.py  backtesting.py runs + QuantStats report (runs isolated)
  sandbox.py          static checks on generated code
  indicators.py       SMA/EMA/RSI/ATR/BBANDS/MACD/… available to strategies
  data.py             data loading + in/out-of-sample split
  journal.py          on-disk state, event stream, dashboard controls
  server.py           FastAPI: state, iterations, SSE events, controls, reports
  static/             dashboard (vanilla JS + vendored lightweight-charts 5.3)
tests/                pytest smoke tests (no API key needed)
```

## Credits

[backtesting.py](https://github.com/kernc/backtesting.py) (AGPL-3.0),
[QuantStats](https://github.com/ranaroussi/quantstats) (Apache-2.0),
[TradingView Lightweight Charts™](https://www.tradingview.com/lightweight-charts/) (Apache-2.0, attribution in the dashboard footer),
[ABIDES](https://github.com/jpmorganchase/abides-jpmc-public) (planned, see PLAN.md).
