# Plan

## Phase 1 (MVP, done)
- Claude-driven propose → backtest → report → learn loop on historical OHLCV (backtesting.py)
- In-sample optimisation, out-of-sample judging, leaderboard, accumulated lessons
- QuantStats tear sheet per iteration
- Live dashboard: hypothesis, streamed reasoning, charts, metrics, history, lessons, pause/stop, human hints
- Mock agent and smoke tests

## Phase 2: robustness
- Walk-forward evaluation (rolling IS/OOS windows) instead of one split
- Final hold-out period that the loop never sees; only the top 3 strategies are tested on it once
- Multi-asset evaluation (e.g. SPY, QQQ, GLD, BTC-USD), with a score of the median Sharpe across assets
- Deflated Sharpe ratio / trial count adjustment for multiple testing
- Realistic costs: spread + slippage model, per-asset commission

## Phase 3: ABIDES market simulation
- Separate Python env for abides-jpmc-public (it pins older dependencies)
- Wrap the top strategies as ABIDES trading agents and run them against background agents
  (noise, value, momentum, market makers) to measure market impact and behaviour in
  regimes that history doesn't cover (flash crash, low liquidity, trending)
- Feed simulation stress-test results back into the review step as extra evidence

## Phase 4: smarter research
- Strategy "families" with explicit exploration vs refinement budget
- Let Claude request specific diagnostics (e.g. performance by regime, by weekday) as tools
- Paper-trading hookup for the top strategy (read-only, behind an explicit flag)
