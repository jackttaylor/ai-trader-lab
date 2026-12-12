"""Runs one strategy in an isolated subprocess.

Usage: python -m trader.backtest_worker <job.json>
Writes <out_dir>/result.json (and report.html via quantstats).
"""
from __future__ import annotations

import json
import math
import sys
import traceback
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

METRICS = {
    "Return [%]": "return_pct",
    "Buy & Hold Return [%]": "buy_hold_pct",
    "Return (Ann.) [%]": "cagr_pct",
    "Volatility (Ann.) [%]": "vol_pct",
    "Sharpe Ratio": "sharpe",
    "Sortino Ratio": "sortino",
    "Calmar Ratio": "calmar",
    "Max. Drawdown [%]": "max_dd_pct",
    "# Trades": "trades",
    "Win Rate [%]": "win_rate_pct",
    "Profit Factor": "profit_factor",
    "Expectancy [%]": "expectancy_pct",
    "Exposure Time [%]": "exposure_pct",
    "SQN": "sqn",
}
MAX_CHART_BARS = 4000


def _clean(v):
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        return None if (math.isnan(v) or math.isinf(v)) else round(float(v), 4)
    return v


def _metrics(stats) -> dict:
    return {k2: _clean(stats.get(k1)) for k1, k2 in METRICS.items()}


def _ts(t) -> int:
    return int(pd.Timestamp(t).timestamp())


def _limit_resources():
    try:
        import resource
        gb = 3 * 1024 ** 3
        resource.setrlimit(resource.RLIMIT_AS, (gb, gb))
    except Exception:
        pass


def build_strategy(code: str):
    from backtesting import Strategy
    from backtesting import lib
    from trader import indicators

    ns = {
        "Strategy": Strategy, "np": np, "pd": pd, "math": math,
        "crossover": lib.crossover, "cross": lib.cross, "barssince": lib.barssince,
        "resample_apply": lib.resample_apply,
        **indicators.ALL,
    }
    exec(compile(code, "<agent_strategy>", "exec"), ns)  # code passed sandbox.check first
    cls = ns["AgentStrategy"]
    # make the class picklable for backtesting.py's multiprocess optimiser
    import types
    mod = types.ModuleType("trader._agent_strategy")
    mod.AgentStrategy = cls
    setattr(mod, cls.__name__, cls)  # pasted code may alias `AgentStrategy = MyStrategy`
    sys.modules[mod.__name__] = mod
    cls.__module__ = mod.__name__
    return cls


def run(job: dict) -> dict:
    from backtesting import Backtest

    out = Path(job["out_dir"])
    df: pd.DataFrame = pd.read_pickle(job["data_path"])
    split = job["split_index"]
    is_df, oos_df = df.iloc[:split], df.iloc[split:]
    Strat = build_strategy(job["code"])
    # costs: commission + slippage are charged per fill; spread widens every fill price
    kw = dict(cash=job.get("cash", 100_000),
              commission=job.get("commission", 0.001) + job.get("slippage_bps", 0) / 1e4,
              spread=job.get("spread_bps", 0) / 1e4,
              exclusive_orders=job.get("exclusive_orders", False), finalize_trades=True)

    # 1) optimise on in-sample only (if the agent supplied a grid)
    grid = {p["name"]: p["values"] for p in job.get("param_grid") or [] if p.get("values")}
    grid = {k: v for k, v in grid.items() if hasattr(Strat, k)}
    best_params = {}
    bt_is = Backtest(is_df, Strat, **kw)
    if grid:
        st_is = bt_is.optimize(**grid, maximize="Sharpe Ratio", max_tries=job.get("max_tries", 60),
                               random_state=0, return_heatmap=False)
        best_params = {k: _clean(getattr(st_is._strategy, k)) for k in grid}
    else:
        st_is = bt_is.run()

    # 2) judge on unseen out-of-sample data with frozen params
    st_oos = Backtest(oos_df, Strat, **kw).run(**best_params)
    # 3) full-period run for the chart
    st_full = Backtest(df, Strat, **kw).run(**best_params)

    eq = st_full._equity_curve["Equity"]
    bh = df.Close / df.Close.iloc[0] * kw["cash"]
    tail = df.iloc[-MAX_CHART_BARS:]
    t0 = tail.index[0]
    trades = st_full._trades
    trade_list = [
        {"entry_time": _ts(r.EntryTime), "exit_time": _ts(r.ExitTime), "size": _clean(r.Size),
         "entry_price": _clean(r.EntryPrice), "exit_price": _clean(r.ExitPrice),
         "pnl": _clean(r.PnL), "return_pct": _clean(r.ReturnPct * 100)}
        for r in trades.itertuples() if r.EntryTime >= t0
    ]
    MAX_TRADES = 5000
    truncated = len(trade_list) > MAX_TRADES
    trade_list = trade_list[-MAX_TRADES:]

    result = {
        "ok": True,
        "best_params": best_params,
        "in_sample": _metrics(st_is),
        "out_of_sample": _metrics(st_oos),
        "full": _metrics(st_full),
        "split_time": _ts(df.index[split]),
        "chart": {
            "candles": [{"time": _ts(t), "open": _clean(r.Open), "high": _clean(r.High),
                         "low": _clean(r.Low), "close": _clean(r.Close)} for t, r in tail.iterrows()],
            "equity": [{"time": _ts(t), "value": _clean(v)} for t, v in eq.loc[t0:].items()],
            "buy_hold": [{"time": _ts(t), "value": _clean(v)} for t, v in bh.loc[t0:].items()],
            "trades": trade_list,
            "trades_truncated": truncated,
        },
    }

    # 4) quantstats tear sheet on the out-of-sample segment
    try:
        import quantstats as qs
        rets = st_oos._equity_curve["Equity"].pct_change().fillna(0)
        bench = oos_df.Close.pct_change().fillna(0)
        rets.index = pd.to_datetime(rets.index); bench.index = rets.index
        qs.reports.html(rets, benchmark=bench, output=str(out / "report.html"),
                        title=f"Iteration {job.get('iteration')} out-of-sample", download_filename="report.html")
        result["report"] = "report.html"
    except Exception as e:  # report is nice-to-have
        result["report_error"] = f"{type(e).__name__}: {e}"
    return result


def main():
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    _limit_resources()
    out = Path(job["out_dir"])
    try:
        result = run(job)
    except Exception as e:
        tb = traceback.format_exc(limit=6)
        result = {"ok": False, "error": f"{type(e).__name__}: {e}", "traceback": tb[-3000:]}
    (out / "result.json").write_text(json.dumps(result), encoding="utf-8")


if __name__ == "__main__":
    main()
