"""Launches the backtest worker in a subprocess with a timeout."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from . import sandbox
from .data import Dataset


def _launch(module: str, job: dict, job_path: Path, result_path: Path, timeout: int) -> dict:
    job_path.write_text(json.dumps(job), encoding="utf-8")
    root = Path(__file__).resolve().parent.parent
    try:
        proc = subprocess.run([sys.executable, "-m", module, str(job_path.resolve())],
                              cwd=root, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"Timed out after {timeout}s"}
    if not result_path.exists():
        return {"ok": False, "error": f"Worker crashed (exit {proc.returncode}): {proc.stderr[-2000:]}"}
    return json.loads(result_path.read_text(encoding="utf-8"))


def run_validation(proposal: dict, best_params: dict, dataset: Dataset, out_dir: Path, *, cash: float,
                   commission: float, spread_bps: float = 0, slippage_bps: float = 0, wf_windows: int = 5,
                   assets: list[str] | None = None, checks: list[str] | None = None, timeout: int = 1800) -> dict:
    """Run the validation suite for one finished iteration; writes and returns validation.json."""
    full_path = out_dir.parent / "dataset_full.pkl"
    if not full_path.exists():
        dataset.full.to_pickle(full_path)
    job = {"code": proposal["code"], "param_grid": proposal.get("param_grid"), "best_params": best_params,
           "full_path": str(full_path.resolve()), "research_len": len(dataset.df), "split_index": dataset.split_index,
           "out_dir": str(out_dir.resolve()), "cash": cash, "commission": commission, "spread_bps": spread_bps,
           "slippage_bps": slippage_bps, "wf_windows": wf_windows, "assets": assets or [], "checks": checks,
           "data_name": dataset.name}
    vp = out_dir / "validation.json"
    if vp.exists():
        vp.unlink()
    return _launch("trader.validate_worker", job, out_dir / "validate_job.json", vp, timeout)


def run_backtest(code: str, param_grid, dataset: Dataset, out_dir: Path, iteration: int,
                 cash: float, commission: float, spread_bps: float = 0, slippage_bps: float = 0,
                 timeout: int = 600) -> dict:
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
           "iteration": iteration, "cash": cash, "commission": commission,
           "spread_bps": spread_bps, "slippage_bps": slippage_bps}
    return _launch("trader.backtest_worker", job, out_dir / "job.json", out_dir / "result.json", timeout)


def score(result: dict, min_trades: int = 8) -> float | None:
    """Single number used for the leaderboard: out-of-sample Sharpe, gated on trade count."""
    if not result.get("ok"):
        return None
    oos = result["out_of_sample"]
    if (oos.get("trades") or 0) < min_trades or oos.get("sharpe") is None:
        return None
    return oos["sharpe"]
