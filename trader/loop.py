"""The research loop: propose -> backtest -> report -> learn -> repeat.

One Claude call per iteration: it judges the previous run (from its numbers) and
proposes the next. Context sent to Claude is a compact numeric table, not prose.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass

from .backtest import run_backtest, run_validation, score
from .data import Dataset
from .journal import Journal


@dataclass
class LoopConfig:
    iterations: int = 10
    cash: float = 100_000
    commission: float = 0.001
    repair_attempts: int = 1
    history_window: int = 15
    max_lessons: int = 12
    max_cost: float | None = None  # USD; stop when the session's API spend passes this
    spread_bps: float = 2.0        # bid/ask spread paid on every fill
    slippage_bps: float = 2.0      # extra adverse price move per fill
    validate_top: int = 3          # validate this many leaders when the session ends
    wf_windows: int = 5
    assets: tuple = ("SPY", "QQQ", "GLD", "ISF.L", "EEM")


def _n(v, d=2):
    return "-" if v is None else f"{v:.{d}f}"


def _row(m: dict | None) -> str:
    if not m:
        return "-"
    return (f"sh {_n(m.get('sharpe'))} ret {_n(m.get('return_pct'), 1)}% bh {_n(m.get('buy_hold_pct'), 1)}% "
            f"dd {_n(m.get('max_dd_pct'), 1)}% tr {m.get('trades', '-')} win {_n(m.get('win_rate_pct'), 0)}%")


def auto_verdict(result: dict, best: float | None) -> str:
    """Numeric verdict, independent of the model's opinion."""
    if not result.get("ok"):
        return "broken"
    s = score(result)
    if s is None:
        return "inconclusive"  # too few out-of-sample trades to judge
    oos = result["out_of_sample"]
    beats_bh = (oos.get("return_pct") or 0) > (oos.get("buy_hold_pct") or 0)
    if s >= 0.5 and (beats_bh or best is None or s >= best):
        return "promising"
    return "rejected" if s < 0.2 else "inconclusive"


def validation_summary(v: dict) -> dict:
    """Compact numbers for the record/dashboard. Holdout is included here but never sent to the agent."""
    if not v.get("ok"):
        return {"error": v.get("error")}
    g = v.get("grade") or {}
    h = ((v.get("holdout") or {}).get("holdout")) or {}
    wf = v.get("walkforward") or {}
    a = v.get("assets") or {}
    rb = v.get("robustness") or {}
    co = {l["multiplier"]: l.get("sharpe") for l in (v.get("costs") or {}).get("levels", [])}
    st = [x for x in (v.get("stress") or {}).get("scenarios", []) if x.get("max_dd_pct") is not None]
    return {"grade": g.get("grade"), "passed": g.get("passed"), "total": g.get("total"),
            "holdout_sharpe": h.get("sharpe"), "holdout_return_pct": h.get("return_pct"), "holdout_bh_pct": h.get("buy_hold_pct"),
            "wf": f"{wf.get('positive')}/{wf.get('count')}" if wf.get("count") else None, "wf_mean_sharpe": wf.get("mean_sharpe"),
            "assets": f"{a.get('positive')}/{a.get('count')}" if a.get("count") else None,
            "robust": rb.get("stable_share"), "sharpe_2x_costs": co.get(2),
            "worst_stress_dd": min((x["max_dd_pct"] for x in st), default=None)}


class ResearchLoop:
    def __init__(self, agent, dataset: Dataset, journal: Journal, cfg: LoopConfig):
        self.agent, self.ds, self.j, self.cfg = agent, dataset, journal, cfg

    # ---- usage -------------------------------------------------------
    def record_usage(self, u: dict) -> None:
        st = self.j.state
        tot = st.setdefault("usage", {"calls": 0, "input_tokens": 0, "output_tokens": 0,
                                      "cache_read_tokens": 0, "cost_usd": 0.0})
        tot["calls"] += 1
        for k in ("input_tokens", "output_tokens", "cache_read_tokens"):
            tot[k] += u.get(k, 0)
        tot["cost_usd"] = round(tot["cost_usd"] + u.get("cost_usd", 0), 5)
        self._iter_cost = getattr(self, "_iter_cost", 0.0) + u.get("cost_usd", 0)
        self.j.update()
        self.j.emit("usage", {**u, "session_cost_usd": tot["cost_usd"]})

    # ---- context for Claude ------------------------------------------
    def _context(self, hints: list[str], repair: tuple[dict, str] | None) -> str:
        st = self.j.state
        its = st["iterations"][-self.cfg.history_window:]
        hist = "\n".join(
            f"#{it['n']} {it['name']} p={it.get('best_params')} | IS {_row(it.get('in_sample'))} | "
            f"OOS {_row(it.get('out_of_sample'))} | {it.get('verdict')}" + (f" | ERR {it['error'][:120]}" if it.get("error") else "")
            for it in its) or "none yet - start with a simple baseline"
        board = ", ".join(f"#{e['n']} {e['score']}" for e in st["leaderboard"][:5]) or "empty"
        lessons = "\n".join(f"- {l}" for l in st["lessons"]) or "none"
        parts = [self.ds.describe(),
                 f"Iteration {st['iteration']}/{st['max_iterations']}. Leaderboard (OOS Sharpe): {board}",
                 f"Lessons:\n{lessons}",
                 f"Experiments (latest last):\n{hist}"]
        vals = [it for it in st["iterations"] if it.get("validation", {}).get("grade")]
        if vals:
            # holdout results are deliberately NOT shown to the agent, so it can't overfit to them
            parts.insert(3, "Robustness checks on leaders (walk-forward windows positive, other markets positive, "
                            "param-nudge stability, Sharpe at 2x costs):\n" + "\n".join(
                f"#{it['n']} {it['name']}: WF {it['validation'].get('wf')} (mean sh {it['validation'].get('wf_mean_sharpe')}), "
                f"markets {it['validation'].get('assets')}, robust {it['validation'].get('robust')}, "
                f"2x-cost sh {it['validation'].get('sharpe_2x_costs')}, worst stress DD {it['validation'].get('worst_stress_dd')}%"
                for it in vals[-6:]))
        prior = st.get("prior") or []
        if prior:
            parts.insert(3, "Best results from earlier sessions (their dataset is shown; re-test rather than assume):\n" + "\n".join(
                f"[{r['data']}] {r['name']} p={r.get('best_params')} | IS {_row(r.get('in_sample'))} | OOS {_row(r.get('out_of_sample'))}"
                for r in prior))
        if hints:
            parts.append("Supervisor guidance (follow it):\n" + "\n".join(f"- {h}" for h in hints))
        if repair:
            prev, err = repair
            parts.append(f"Your code for this iteration FAILED:\n{err[-1500:]}\nCode:\n{prev['code']}\nFix it; "
                         "set previous_verdict to 'none'.")
        return "\n\n".join(parts)

    # ---- control -----------------------------------------------------
    def _check_control(self) -> bool:
        announced = False
        while True:
            c = self.j.read_control()
            if c.get("stop"):
                return False
            if not c.get("paused"):
                if announced:
                    self.j.update(status="running"); self.j.emit("control", "Resumed")
                return True
            if not announced:
                self.j.update(status="paused"); self.j.emit("control", "Paused by supervisor")
                announced = True
            time.sleep(1)

    def _over_budget(self) -> bool:
        spent = self.j.state.get("usage", {}).get("cost_usd", 0) - self._start_cost
        if self.cfg.max_cost is not None and spent >= self.cfg.max_cost:
            self.j.emit("control", f"Spend limit reached: ${spent:.2f} of ${self.cfg.max_cost:.2f} this launch")
            return True
        return False

    # ---- main --------------------------------------------------------
    def run(self) -> None:
        j = self.j
        start = j.state["iteration"]
        self._start_cost = j.state.get("usage", {}).get("cost_usd", 0)
        j.update(status="running", max_iterations=start + self.cfg.iterations, model=getattr(self.agent, "model", "?"),
                 dataset=self.ds.describe(), max_cost=self.cfg.max_cost)
        j.emit("session", {"dataset": self.ds.describe(), "model": j.state["model"]})
        for n in range(start + 1, start + self.cfg.iterations + 1):
            if not self._check_control() or self._over_budget():
                break
            j.update(iteration=n)
            try:
                self._iteration(n)
            except Exception as e:  # keep the loop alive; record and move on
                j.emit("error", f"Iteration {n} aborted: {type(e).__name__}: {e}")
                j.state["iterations"].append({"n": n, "name": "(aborted)", "error": str(e)[:300],
                                              "verdict": "broken", "score": None})
                j.update()
        if not j.read_control().get("stop") and self.cfg.validate_top > 0:
            for e in j.state["leaderboard"][: self.cfg.validate_top]:
                if j.read_control().get("stop"):
                    break
                it = next(x for x in j.state["iterations"] if x["n"] == e["n"])
                if not it.get("validation"):
                    self.validate(e["n"])
        stopped = j.read_control().get("stop")
        j.update(status="stopped" if stopped else "finished", phase="idle", current=None)
        j.emit("session_end", {"best": j.state["leaderboard"][:1], "usage": j.state.get("usage")})

    def validate(self, n: int, checks: list[str] | None = None) -> dict:
        """Holdout, walk-forward, other markets, costs, robustness and stress tests for iteration n."""
        j = self.j
        it = next(x for x in j.state["iterations"] if x["n"] == n)
        j.set_phase("validating", f"#{n} {it['name']}: holdout, walk-forward, markets, costs, robustness, stress")
        proposal = json.loads((j.iter_dir(n) / "proposal.json").read_text(encoding="utf-8"))
        v = run_validation(proposal, it.get("best_params") or {}, self.ds, j.iter_dir(n), cash=self.cfg.cash,
                           commission=self.cfg.commission, spread_bps=self.cfg.spread_bps,
                           slippage_bps=self.cfg.slippage_bps, wf_windows=self.cfg.wf_windows,
                           assets=list(self.cfg.assets), checks=checks)
        it["validation"] = validation_summary(v)
        j.update()
        j.emit("validation", {"n": n, "name": it["name"], **it["validation"]})
        return v

    def _apply_previous_note(self, proposal: dict) -> None:
        """Attach Claude's one-line judgement of the previous run to that run."""
        st = self.j.state
        prev = next((it for it in reversed(st["iterations"]) if it.get("name") != "(aborted)"), None)
        if prev and proposal.get("previous_note") and not prev.get("note"):
            prev["note"] = proposal["previous_note"]
            prev["model_verdict"] = proposal.get("previous_verdict")
            self.j.save(prev["n"], "review.json", {"verdict": prev["verdict"], "model_verdict": prev["model_verdict"],
                                                   "note": prev["note"]})
            self.j.emit("note", {"n": prev["n"], "note": prev["note"]})
        lesson = (proposal.get("lesson") or "").strip()
        if lesson and lesson not in st["lessons"]:
            st["lessons"] = (st["lessons"] + [lesson])[-self.cfg.max_lessons:]
            self.j.emit("lesson", lesson)

    def _iteration(self, n: int) -> None:
        j = self.j
        self._iter_cost = 0.0
        hints = j.pop_hints()
        for h in hints:
            j.emit("hint", h)
        repair = None
        for attempt in range(self.cfg.repair_attempts + 1):
            j.set_phase("proposing", "Repairing code" if repair else "Reviewing last run, designing next")
            proposal = self.agent.propose(self._context(hints, repair))
            if not repair:
                self._apply_previous_note(proposal)
            j.save(n, "proposal.json", proposal)
            j.save(n, "strategy.py", proposal["code"])
            j.update(current={"n": n, "name": proposal["strategy_name"], "hypothesis": proposal["hypothesis"],
                              "param_grid": proposal["param_grid"]})
            j.emit("hypothesis", {"strategy_name": proposal["strategy_name"], "hypothesis": proposal["hypothesis"]})

            j.set_phase("backtesting", f"Optimising in-sample, testing out-of-sample (attempt {attempt+1})")
            t0 = time.time()
            result = run_backtest(proposal["code"], proposal["param_grid"], self.ds, j.iter_dir(n), n,
                                  self.cfg.cash, self.cfg.commission, self.cfg.spread_bps, self.cfg.slippage_bps)
            if result.get("ok"):
                break
            j.emit("error", {"message": result.get("error")})
            repair = (proposal, (result.get("error") or "") + "\n" + (result.get("traceback") or ""))

        st = j.state
        s = score(result)
        best = st["leaderboard"][0]["score"] if st["leaderboard"] else None
        verdict = auto_verdict(result, best)
        record = {"n": n, "name": proposal["strategy_name"], "hypothesis": proposal["hypothesis"],
                  "best_params": result.get("best_params"), "in_sample": result.get("in_sample"),
                  "out_of_sample": result.get("out_of_sample"), "score": s, "verdict": verdict,
                  "error": None if result.get("ok") else (result.get("error") or "")[:300],
                  "has_report": bool(result.get("report")), "cost_usd": round(self._iter_cost, 4),
                  "seconds": round(time.time() - t0, 1)}
        st["iterations"].append(record)
        j.save(n, "review.json", {"verdict": verdict})
        board = [r for r in st["iterations"] if r.get("score") is not None]
        st["leaderboard"] = [{"n": r["n"], "name": r["name"], "score": r["score"]}
                             for r in sorted(board, key=lambda r: r["score"], reverse=True)]
        j.update(current=None)
        j.emit("result", {k: record[k] for k in ("n", "name", "verdict", "score", "in_sample", "out_of_sample",
                                                 "best_params", "error", "cost_usd", "seconds")})
