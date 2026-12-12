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
- Running many iterations on the same OOS window is a form of selection bias, so the most recent
  15% of the data (`--holdout 0.15`) is a **final holdout** the agent never sees.
- At the end of a session the top `--validate-top 3` strategies are validated (or press **Validate** on any
  iteration). Each gets a grade, A to F, from six checks:
  1. **Holdout**: Sharpe on the hidden period, params frozen.
  2. **Walk-forward**: re-optimise on expanding windows (`--wf-windows 5`), scored on the share of positive windows.
  3. **Other markets**: same params on `--assets SPY,QQQ,GLD,ISF.L,EEM`.
  4. **Costs**: every run pays `--spread-bps 2` and `--slippage-bps 2`; the check reruns at 2x and 4x.
  5. **Robustness**: params nudged ±10/20% and randomly; share of variants that stay profitable.
  6. **Stress**: synthetic crash, high volatility, bear market and thin liquidity, plus ABIDES days (below).
- The agent sees validation results (never holdout numbers) and is asked to build on what survives.

## ABIDES stress tests (optional)

[ABIDES](https://github.com/jpmorganchase/abides-jpmc-public) simulates a full limit order book with
noise, value, momentum and market-maker agents. When it's installed, stress validation adds three
simulated trading days: a normal day, a shock day (large jumps in fundamental value), and a thin day
(few traders, slow market maker, backtested at a 25bp spread). Install it in your venv:

```
pip install --no-deps "git+https://github.com/jpmorganchase/abides-jpmc-public#subdirectory=abides-core"
pip install --no-deps "git+https://github.com/jpmorganchase/abides-jpmc-public#subdirectory=abides-markets"
pip install coloredlogs scipy
```

`--no-deps` skips ABIDES' old pins, such as `pomegranate<1.0`, which won't build on recent Python.
The lab ships a small stand-in for the one pomegranate function ABIDES uses, and patches a pandas
time-unit change. Needs Git on PATH. The first validation simulates the days (about 45s), and later
ones reuse `data_cache/abides_v1_seed7.pkl`. Without ABIDES, the synthetic stress tests still run.

## Paper trading (fake money)

Open **◎ PAPER** from the launcher, or press **◎ PAPER TRADE** on any run in the dashboard. A paper
account follows that strategy with its fitted params frozen:

- Each check pulls recent bars from Yahoo, asks the strategy (in a subprocess) what exposure it wants
  now, and moves the fake account toward it. Fills pay the session's spread, slippage and commission.
- It checks every 15 min on daily bars, 10 min on hourly and 2 min on 5m. Change this per account or
  in Settings. Equity, buy & hold, exposure and every fill show live on the Paper desk.
- Accounts keep running while `python -m trader run` is open, and resume when you start it again.
- Strategies built on `builtin:` or `csv:` data have no live feed, so they **replay** the hidden
  holdout period one bar per second instead. Type a Yahoo ticker in Symbol to run them live.
- Yahoo prices can be delayed about 15 minutes, and daily bars use today's price so far. Nothing is
  ever sent to a broker.

## Your own code (paste in)

Open **⌨ YOUR CODE** on the launcher (or `http://127.0.0.1:8765/code`) and paste a backtesting.py `Strategy`
class. Whole scripts from the backtesting.py docs are fine: `from backtesting.test import ...`, `Backtest(...)`,
`bt.run()`, `print()` and `plot()` lines are skipped, and the data you pick on the page is used instead.
No API calls, no cost.

- **✓ Check code** finds your Strategy class and its numeric class attributes (`n1 = 10`). Type values to try
  (`10,20,30` or `5:50:5`) and the best combo is picked on in-sample data, then judged out-of-sample.
- **▶ Backtest my code** runs it as a new session, or adds it to an existing one (same data, so it ranks against
  Claude's runs). Tick **validation** for the A-F grade and **paper trade** to start a fake-money account
  straight after. Results also show on the dashboard and paper desk.
- Same rules as Claude's code: runs in a separate process with a timeout; imports limited to numpy, pandas,
  math, statistics and backtesting. SMA, EMA, RSI, ATR, BBANDS, MACD, ROC, DONCHIAN, ZSCORE and crossover are
  available without imports.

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
[ABIDES](https://github.com/jpmorganchase/abides-jpmc-public) (BSD-3-Clause).
