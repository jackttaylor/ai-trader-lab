"""Launches the backtest worker in a subprocess with a timeout."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from . import sandbox
from .data import Dataset


def run_backtest(code: str, param_grid, dataset: Dataset, out_dir: Path, iteration: int,
                 cash: float, commission: float, timeout: int = 600) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        sandbox.check(code)
    except sandbox.UnsafeCode as e:
        return {"ok": False, "error": f"Rejected by sandbox: {e}"}
    data_path = out_dir.parent / "dataset.pkl"
    if not data_path.exists():
        dataset.df.to_pickle(data_path)
    job = {"code": code, "param_grid": param_grid, "data_path": str(data_path.resolve()),
           "split_index": dataset.split_index, "out_dir": str(out_dir.resolve()),
           "iteration": iteration, "cash": cash, "commission": commission}
    job_path = out_dir / "job.json"
    job_path.write_text(json.dumps(job), encoding="utf-8")
    root = Path(__file__).resolve().parent.parent
    try:
        proc = subprocess.run([sys.executable, "-m", "trader.backtest_worker", str(job_path.resolve())],
                              cwd=root, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"Backtest timed out after {timeout}s"}
    res_path = out_dir / "result.json"
    if not res_path.exists():
        return {"ok": False, "error": f"Worker crashed (exit {proc.returncode}): {proc.stderr[-2000:]}"}
    return json.loads(res_path.read_text(encoding="utf-8"))


def score(result: dict, min_trades: int = 8) -> float | None:
    """Single number used for the leaderboard: out-of-sample Sharpe, gated on trade count."""
    if not result.get("ok"):
        return None
    oos = result["out_of_sample"]
    if (oos.get("trades") or 0) < min_trades or oos.get("sharpe") is None:
        return None
    return oos["sharpe"]
