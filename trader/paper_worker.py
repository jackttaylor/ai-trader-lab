"""Asks a strategy what position it wants right now (isolated subprocess, like the backtest worker).

Usage: python -m trader.paper_worker <job.json>
job: code, params, data_path, out_path. Writes {"ok", "exposure", "price", "time"}.

The strategy runs over recent bars with its frozen params. backtesting.py fills orders on the next
bar's open, so a flat "phantom" bar at the last close is appended: orders placed on the latest bar
fill there, and the position after it is what the strategy wants now.
"""
from __future__ import annotations

import json
import sys
import traceback
import warnings
from pathlib import Path

import pandas as pd

warnings.filterwarnings("ignore")


def target_exposure(code: str, params: dict, df: pd.DataFrame) -> dict:
    from backtesting import Backtest

    from trader.backtest_worker import build_strategy

    Strat = build_strategy(code)
    params = {k: v for k, v in (params or {}).items() if hasattr(Strat, k)}
    last = df.iloc[-1]
    step = df.index[-1] - df.index[-2] if len(df) > 1 else pd.Timedelta("1D")
    phantom = pd.DataFrame([{**last.to_dict(), "Open": last.Close, "High": last.Close, "Low": last.Close}],
                           index=[df.index[-1] + step])
    data = pd.concat([df, phantom])
    stats = Backtest(data, Strat, cash=1_000_000_000, commission=0, finalize_trades=False).run(**params)
    pos = stats._strategy.position
    eq = float(stats._equity_curve["Equity"].iloc[-1])
    price = float(last.Close)
    exposure = (pos.size * price / eq) if eq > 0 else 0.0
    return {"ok": True, "exposure": round(max(-1.0, min(1.0, exposure)), 4), "price": price,
            "time": str(df.index[-1])}


def main():
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    try:
        df = pd.read_pickle(job["data_path"])
        res = target_exposure(job["code"], job.get("params") or {}, df)
    except Exception as e:
        res = {"ok": False, "error": f"{type(e).__name__}: {e}", "traceback": traceback.format_exc(limit=4)[-2000:]}
    Path(job["out_path"]).write_text(json.dumps(res), encoding="utf-8")


if __name__ == "__main__":
    main()
