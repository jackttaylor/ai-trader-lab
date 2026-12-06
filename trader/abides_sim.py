"""Optional ABIDES market simulation for stress tests.

ABIDES (github.com/jpmorganchase/abides-jpmc-public) simulates a limit order book with
hundreds of noise, value, momentum and market-maker agents. We run one simulated trading day
per scenario, take the mid price as 1-minute OHLC bars and backtest the strategy on them.

Install (optional):
  pip install "git+https://github.com/jpmorganchase/abides-jpmc-public#subdirectory=abides-core"
  pip install "git+https://github.com/jpmorganchase/abides-jpmc-public#subdirectory=abides-markets"
ABIDES needs `pomegranate<1.0`, which doesn't build on current Python; a tiny stand-in is
provided below so you don't need it.
"""
from __future__ import annotations

import json
import sys
import types

import numpy as np
import pandas as pd


def _install_pomegranate_shim() -> None:
    """ABIDES only uses pomegranate.GeneralMixtureModel to sample order sizes. Provide that in numpy."""
    if "pomegranate" in sys.modules:
        return
    try:
        import pomegranate  # noqa: F401  (real one installed: use it)
        return
    except Exception:
        pass

    class GeneralMixtureModel:
        def __init__(self, dists, weights):
            self.dists, self.weights = dists, np.asarray(weights, float) / np.sum(weights)

        @classmethod
        def from_json(cls, s):
            d = json.loads(s)
            return cls([(x["name"], x["parameters"]) for x in d["distributions"]], d["weights"])

        def sample(self, random_state=None):
            rs = random_state if random_state is not None else np.random
            name, (a, b) = self.dists[rs.choice(len(self.dists), p=self.weights)]
            return float(rs.lognormal(a, b) if name == "LogNormalDistribution" else rs.normal(a, b))

    mod = types.ModuleType("pomegranate")
    mod.GeneralMixtureModel = GeneralMixtureModel
    sys.modules["pomegranate"] = mod


def _patch_time_units() -> None:
    """ABIDES assumes pandas returns nanoseconds; pandas 3 defaults to microseconds. Force ns."""
    import abides_core.utils as u
    if getattr(u, "_ns_patched", False):
        return
    u.str_to_ns = lambda s: int(pd.to_timedelta(s).as_unit("ns").value)
    u.datetime_str_to_ns = lambda s: int(pd.Timestamp(s).as_unit("ns").value)
    u._ns_patched = True


def _no_disk_logs() -> None:
    """ABIDES always writes ./log/<id>/summary_log.bz2; we only need the order book in memory."""
    from abides_core.kernel import Kernel
    Kernel.write_summary_log = lambda self: None


def _prepare() -> None:
    _install_pomegranate_shim()
    _patch_time_units()
    _no_disk_logs()


def available() -> bool:
    try:
        _prepare()
        import abides_markets  # noqa: F401
        return True
    except Exception:
        return False


def simulate(seed: int = 1, end_time: str = "16:00:00", **overrides) -> pd.DataFrame:
    """One simulated trading day (09:30 to end_time) as 1-minute OHLC bars of the mid price."""
    _prepare()
    from abides_core import abides
    from abides_markets.configs import rmsc04

    # pass the date as nanosecond datetime64: newer pandas defaults to microseconds, which ABIDES can't int()
    cfg = rmsc04.build_config(seed=seed, date=np.datetime64("2021-02-05T00:00:00", "ns"), end_time=end_time,
                              stdout_log_level="ERROR", log_orders=False, **overrides)
    state = abides.run(cfg)
    l1 = state["agents"][0].order_books["ABM"].get_L1_snapshots()
    b, a = l1["best_bids"], l1["best_asks"]
    n = min(len(b), len(a))
    df = pd.DataFrame({"t": b[:n, 0], "bid": b[:n, 1], "ask": a[:n, 1]}).dropna()
    df["mid"] = (df.bid.astype(float) + df.ask.astype(float)) / 2 / 100  # cents -> dollars
    df.index = pd.to_datetime(df.t.astype("int64"))
    bars = df.mid.resample("1min").ohlc().dropna()
    bars.columns = ["Open", "High", "Low", "Close"]
    bars["Volume"] = 0
    bars.attrs["median_spread_bps"] = float(((df.ask.astype(float) - df.bid.astype(float)) / (df.mid * 100) * 1e4).median())
    return bars


SCENARIOS = {
    # calm baseline market
    "normal_day": {},
    # frequent large jumps in the fundamental value plus higher volatility
    "shock_day": {"megashock_lambda_a": 1e-12, "megashock_mean": 4000, "megashock_var": 500_000, "fund_vol": 2e-4},
    # few traders and a slow market maker: gappier prices. ABIDES' book stays tight, so the stress
    # backtest also charges a wide spread (see THIN_COSTS) to model what you'd really pay.
    "thin_liquidity": {"num_noise_agents": 60, "num_value_agents": 12, "num_momentum_agents": 2,
                       "mm_window_size": 200, "mm_pov": 0.01},
}
THIN_COSTS = {"spread_bps": 25.0, "slippage_bps": 15.0}


def scenarios(seed: int = 7, cache_dir: str | None = "data_cache") -> dict[str, pd.DataFrame]:
    """All scenarios for a seed. Cached on disk: a simulated day takes 5-25 s, so only the first run pays."""
    from pathlib import Path
    path = Path(cache_dir) / f"abides_v1_seed{seed}.pkl" if cache_dir else None
    if path and path.exists():
        try:
            return pd.read_pickle(path)
        except Exception:
            pass
    out = {name: simulate(seed=seed, **kw) for name, kw in SCENARIOS.items()}
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.to_pickle(out, path)
    return out
