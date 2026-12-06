"""Validation suite for a finished strategy. Runs in its own process (like backtest_worker).

Checks (each optional, all compute-only, no API calls):
  holdout      frozen params on the final period the agent never saw
  walkforward  re-optimise on an expanding window, test on the next slice, K times
  assets       frozen params on other markets over the same dates
  costs        out-of-sample result at 2x and 4x trading costs
  robustness   nudge each parameter +/-10-20% and see if performance survives
  stress       crash / high-vol / bear / thin-liquidity scenarios (ABIDES if installed, else synthetic)

Usage: python -m trader.validate_worker <job.json>   -> writes <out_dir>/validation.json
"""
from __future__ import annotations

import json
import math
import random
import sys
import traceback
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")


# ---------------------------------------------------------------- helpers
def _f(v, d=4):
    if v is None:
        return None
    v = float(v)
    return None if (math.isnan(v) or math.isinf(v)) else round(v, d)


def _ppy(index: pd.DatetimeIndex) -> int:
    days = pd.DatetimeIndex(index.normalize().unique())
    return 365 if (days.dayofweek >= 5).mean() > 0.05 else 252


def seg_metrics(stats, close: pd.Series, start=None, end=None) -> dict:
    """Metrics for one time slice of a run (so indicators keep their warm-up history)."""
    eq = stats._equity_curve["Equity"]
    eq = eq.loc[start:end] if (start is not None or end is not None) else eq
    if len(eq) < 3:
        return {"bars": len(eq)}
    daily = eq.resample("1D").last().dropna()
    r = daily.pct_change().dropna()
    ppy = _ppy(eq.index)
    # a single simulated day has no daily returns to annualise: report no Sharpe rather than a fake 0
    sharpe = (r.mean() / r.std() * math.sqrt(ppy) if r.std() > 0 else 0.0) if len(r) >= 3 else None
    dd = (eq / eq.cummax() - 1).min() * 100
    tr = stats._trades
    if len(tr):
        tr = tr[(tr.EntryTime >= eq.index[0]) & (tr.EntryTime <= eq.index[-1])]
    c = close.loc[eq.index[0]:eq.index[-1]]
    bh_dd = (c / c.cummax() - 1).min() * 100
    return {"bh_max_dd_pct": _f(bh_dd, 2), "bars": len(eq), "start": str(eq.index[0].date()), "end": str(eq.index[-1].date()),
            "sharpe": _f(sharpe, 3), "return_pct": _f((eq.iloc[-1] / eq.iloc[0] - 1) * 100, 2),
            "buy_hold_pct": _f((c.iloc[-1] / c.iloc[0] - 1) * 100, 2), "max_dd_pct": _f(dd, 2), "trades": int(len(tr))}


class Ctx:
    def __init__(self, job):
        from trader.backtest_worker import build_strategy
        self.job = job
        self.Strat = build_strategy(job["code"])
        self.full: pd.DataFrame = pd.read_pickle(job["full_path"])
        self.research = self.full.iloc[: job["research_len"]]
        self.split = job["split_index"]
        self.params = {k: v for k, v in (job.get("best_params") or {}).items() if hasattr(self.Strat, k)}
        self.grid = {p["name"]: p["values"] for p in job.get("param_grid") or [] if p.get("values") and hasattr(self.Strat, p["name"])}

    def kw(self, cost_mult=1.0, spread_bps=None, slippage_bps=None):
        j = self.job
        sp = (j.get("spread_bps", 0) if spread_bps is None else spread_bps) * cost_mult
        sl = (j.get("slippage_bps", 0) if slippage_bps is None else slippage_bps) * cost_mult
        return dict(cash=j.get("cash", 100_000), commission=j.get("commission", 0.001) * cost_mult + sl / 1e4,
                    spread=sp / 1e4, finalize_trades=True)

    def run(self, df, params=None, **kw):
        from backtesting import Backtest
        return Backtest(df, self.Strat, **self.kw(**kw)).run(**(self.params if params is None else params))


# ---------------------------------------------------------------- checks
def check_holdout(c: Ctx) -> dict:
    if len(c.full) == len(c.research):
        return {"skipped": "No holdout period was reserved for this session"}
    st = c.run(c.full)
    hold_start = c.full.index[len(c.research)]
    oos_start, oos_end = c.research.index[c.split], c.research.index[-1]
    return {"oos": seg_metrics(st, c.full.Close, oos_start, oos_end),
            "holdout": seg_metrics(st, c.full.Close, hold_start, None)}


def check_walkforward(c: Ctx, k: int) -> dict:
    from backtesting import Backtest
    n = len(c.research)
    cuts = [int(n * (0.4 + 0.6 * i / k)) for i in range(k + 1)]
    windows = []
    for i in range(k):
        train = c.research.iloc[: cuts[i]]
        params = c.params
        if c.grid:
            try:
                st = Backtest(train, c.Strat, **c.kw()).optimize(**c.grid, maximize="Sharpe Ratio", max_tries=25, random_state=i)
                params = {p: _f(getattr(st._strategy, p), 6) for p in c.grid}
                params = {p: int(v) if float(v).is_integer() and isinstance(getattr(c.Strat, p), int) else v for p, v in params.items()}
            except Exception:
                params = c.params
        full = c.run(c.research.iloc[: cuts[i + 1]], params)
        m = seg_metrics(full, c.research.Close, c.research.index[cuts[i]], c.research.index[cuts[i + 1] - 1])
        windows.append({**m, "params": params})
    sh = [w["sharpe"] for w in windows if w.get("sharpe") is not None]
    return {"windows": windows, "positive": sum(s > 0 for s in sh), "count": len(sh),
            "consistency": _f(sum(s > 0 for s in sh) / len(sh), 2) if sh else None,
            "mean_sharpe": _f(np.mean(sh), 3) if sh else None, "std_sharpe": _f(np.std(sh), 3) if sh else None}


def check_assets(c: Ctx, assets: list[str]) -> dict:
    from trader import data as data_mod
    j = c.job
    start, end = str(c.full.index[0].date()), str(c.full.index[-1].date())
    rows = []
    for a in assets:
        if a == j.get("data_name"):
            continue
        try:
            if a.startswith("builtin:") or a.startswith("csv:"):
                df = data_mod.load(a, None, None, j.get("interval", "1d"), 0.3, 0).df
            else:
                df = data_mod._normalise(data_mod._download(a, start, end, j.get("interval", "1d")))
            if len(df) < 200:
                raise ValueError(f"only {len(df)} bars")
            st = c.run(df)
            rows.append({"asset": a, **seg_metrics(st, df.Close)})
        except Exception as e:
            rows.append({"asset": a, "error": f"{type(e).__name__}: {str(e)[:120]}"})
    ok = [r for r in rows if r.get("sharpe") is not None]
    return {"assets": rows, "positive": sum(r["sharpe"] > 0 for r in ok), "count": len(ok),
            "beat_bh": sum((r["return_pct"] or 0) > (r["buy_hold_pct"] or 0) for r in ok)}


def check_costs(c: Ctx) -> dict:
    oos_start = c.research.index[c.split]
    out = []
    for mult in (1, 2, 4):
        st = c.run(c.research, cost_mult=mult)
        out.append({"multiplier": mult, **seg_metrics(st, c.research.Close, oos_start, None)})
    return {"levels": out}


def check_robustness(c: Ctx) -> dict:
    base_params = dict(c.params) or {k: getattr(c.Strat, k) for k in c.grid}
    base_params = {k: v for k, v in base_params.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    if not base_params:
        return {"skipped": "Strategy has no numeric parameters"}
    oos_start = c.research.index[c.split]

    def score(p):
        try:
            return seg_metrics(c.run(c.research, p), c.research.Close, oos_start, None).get("sharpe")
        except Exception:
            return None

    def nudge(v, f):
        nv = v * f
        if isinstance(v, int):
            nv = max(1, int(round(nv)))
        return nv

    base = score(base_params)
    trials = []
    for name, v in base_params.items():
        for f in (0.8, 0.9, 1.1, 1.2):
            p = {**base_params, name: nudge(v, f)}
            if p[name] != v:
                trials.append({"change": f"{name} x{f}", "params": p, "sharpe": score(p)})
    rng = random.Random(0)
    for i in range(6):
        p = {k: nudge(v, rng.uniform(0.8, 1.2)) for k, v in base_params.items()}
        trials.append({"change": f"all random #{i + 1}", "params": p, "sharpe": score(p)})
    sh = [t["sharpe"] for t in trials if t["sharpe"] is not None]
    keep = sum(s >= 0.5 * base for s in sh) if base and base > 0 else sum(s > 0 for s in sh)
    return {"base_sharpe": base, "trials": trials, "stable_share": _f(keep / len(sh), 2) if sh else None,
            "min": _f(min(sh), 3) if sh else None, "median": _f(float(np.median(sh)), 3) if sh else None}


# ------------------------------------------------------------- stress tests
def _rebuild_ohlc(template: pd.DataFrame, close: np.ndarray) -> pd.DataFrame:
    """Give a synthetic close path the template's intrabar shape (high/low/open relative to close)."""
    t = template.reset_index(drop=True)
    rel_o, rel_h, rel_l = (t.Open / t.Close).to_numpy(), (t.High / t.Close).to_numpy(), (t.Low / t.Close).to_numpy()
    df = pd.DataFrame({"Open": close * rel_o, "High": close * np.maximum(rel_h, 1), "Low": close * np.minimum(rel_l, 1),
                       "Close": close, "Volume": t.Volume.to_numpy()}, index=template.index)
    df["High"] = df[["Open", "High", "Close"]].max(axis=1)
    df["Low"] = df[["Open", "Low", "Close"]].min(axis=1)
    return df


def synthetic_scenarios(df: pd.DataFrame, seed=0) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    r = np.log(df.Close).diff().dropna().to_numpy()
    n = len(r)
    p0 = df.Close.iloc[0]

    def path(rets):
        return p0 * np.exp(np.concatenate([[0], np.cumsum(rets)]))[: len(df)]

    def bootstrap(scale=1.0, drift=0.0, block=20):
        out = []
        while len(out) < n:
            s = rng.integers(0, n - block)
            out.extend(r[s:s + block])
        out = np.array(out[:n])
        return (out - out.mean()) * scale + out.mean() + drift

    crash = r.copy()
    at = int(n * 0.6)
    crash[at:at + 5] = np.log(0.75) / 5                      # -25% over 5 bars
    crash[at + 5:at + 65] = crash[at + 5:at + 65] * 3          # volatility stays 3x for 60 bars
    ppy = _ppy(df.index)
    return {
        "crash": _rebuild_ohlc(df, path(crash)),
        "high_volatility": _rebuild_ohlc(df, path(bootstrap(scale=2.0))),
        "bear_market": _rebuild_ohlc(df, path(bootstrap(drift=np.log(0.7) / ppy - r.mean()))),
    }


def abides_scenarios() -> dict[str, pd.DataFrame] | None:
    """Simulated intraday markets from ABIDES (if installed): a normal day, a fundamental crash, thin liquidity."""
    try:
        from trader import abides_sim
    except Exception:
        return None
    if not abides_sim.available():
        return None
    return abides_sim.scenarios()


def check_stress(c: Ctx) -> dict:
    out = {"engine": "synthetic", "scenarios": []}
    for name, df in synthetic_scenarios(c.research).items():
        try:
            out["scenarios"].append({"scenario": name, **seg_metrics(c.run(df), df.Close)})
        except Exception as e:
            out["scenarios"].append({"scenario": name, "error": str(e)[:150]})
    try:
        st = c.run(c.research, spread_bps=50, slippage_bps=30)
        out["scenarios"].append({"scenario": "thin_liquidity (50bp spread, 30bp slippage)",
                                 **seg_metrics(st, c.research.Close, c.research.index[c.split], None)})
    except Exception as e:
        out["scenarios"].append({"scenario": "thin_liquidity", "error": str(e)[:150]})
    ab = abides_scenarios()
    if ab:
        from trader.abides_sim import THIN_COSTS
        out["engine"] = "synthetic + ABIDES"
        for name, df in ab.items():
            label, kw = f"abides_{name}", {}
            if name == "thin_liquidity":
                kw = {"spread_bps": max(THIN_COSTS["spread_bps"], df.attrs.get("median_spread_bps", 0)),
                      "slippage_bps": THIN_COSTS["slippage_bps"]}
                label += f" ({kw['spread_bps']:.0f}bp spread)"
            try:
                out["scenarios"].append({"scenario": label, **seg_metrics(c.run(df, **kw), df.Close)})
            except Exception as e:
                out["scenarios"].append({"scenario": label, "error": str(e)[:150]})
    else:
        out["note"] = "ABIDES not installed; see README to enable simulated-market stress tests."
    return out


# ------------------------------------------------------------------ grade
def grade(v: dict) -> dict:
    checks = []

    def add(name, passed, detail):
        if passed is not None:
            checks.append({"check": name, "pass": bool(passed), "detail": detail})

    h = (v.get("holdout") or {}).get("holdout") or {}
    if h.get("sharpe") is not None:
        add("Holdout Sharpe > 0.5", h["sharpe"] > 0.5, f"{h['sharpe']}")
    wf = v.get("walkforward") or {}
    if wf.get("consistency") is not None:
        add("Walk-forward: >= 60% windows positive", wf["consistency"] >= 0.6, f"{wf['positive']}/{wf['count']}")
    a = v.get("assets") or {}
    if a.get("count"):
        add("Other markets: >= half positive", a["positive"] >= a["count"] / 2, f"{a['positive']}/{a['count']}")
    co = (v.get("costs") or {}).get("levels") or []
    x2 = next((l for l in co if l["multiplier"] == 2), None)
    if x2 and x2.get("sharpe") is not None:
        add("Survives 2x costs (Sharpe > 0)", x2["sharpe"] > 0, f"{x2['sharpe']}")
    rb = v.get("robustness") or {}
    if rb.get("stable_share") is not None:
        add("Parameter nudges keep >= 60%", rb["stable_share"] >= 0.6, f"{rb['stable_share']}")
    sc = [s for s in (v.get("stress") or {}).get("scenarios", []) if s.get("max_dd_pct") is not None]
    if sc:
        worst = min(s["max_dd_pct"] for s in sc)
        worst_bh = min((s.get("bh_max_dd_pct") or 0) for s in sc)
        add("Stress: worst drawdown smaller than buy & hold's", worst > worst_bh, f"{worst}% vs {worst_bh}%")
    passed = sum(c["pass"] for c in checks)
    frac = passed / len(checks) if checks else 0
    letter = "A" if frac >= 0.9 else "B" if frac >= 0.75 else "C" if frac >= 0.55 else "D" if frac >= 0.35 else "F"
    return {"grade": letter, "passed": passed, "total": len(checks), "checks": checks}


def run(job: dict) -> dict:
    c = Ctx(job)
    want = set(job.get("checks") or ["holdout", "walkforward", "assets", "costs", "robustness", "stress"])
    out: dict = {"ok": True, "params": c.params}
    steps = [("holdout", lambda: check_holdout(c)),
             ("walkforward", lambda: check_walkforward(c, int(job.get("wf_windows", 5)))),
             ("assets", lambda: check_assets(c, job.get("assets") or [])),
             ("costs", lambda: check_costs(c)),
             ("robustness", lambda: check_robustness(c)),
             ("stress", lambda: check_stress(c))]
    for name, fn in steps:
        if name in want:
            try:
                out[name] = fn()
            except Exception as e:
                out[name] = {"error": f"{type(e).__name__}: {e}"}
    out["grade"] = grade(out)
    return out


def main():
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    out = Path(job["out_dir"])
    try:
        res = run(job)
    except Exception as e:
        res = {"ok": False, "error": f"{type(e).__name__}: {e}", "traceback": traceback.format_exc(limit=5)[-2500:]}
    (out / "validation.json").write_text(json.dumps(res, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
