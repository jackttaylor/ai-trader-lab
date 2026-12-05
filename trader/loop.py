"""The research loop: propose -> backtest -> report -> review/learn -> repeat."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass

from .backtest import run_backtest, score
from .data import Dataset
from .journal import Journal

KEY_METRICS = ["return_pct", "sharpe", "sortino", "max_dd_pct", "trades", "win_rate_pct", "exposure_pct"]


@dataclass
class LoopConfig:
    iterations: int = 10
    cash: float = 100_000
    commission: float = 0.001
    repair_attempts: int = 2
    history_window: int = 10
    max_lessons: int = 30


def _fmt(m: dict | None) -> str:
    if not m:
        return "n/a"
    return ", ".join(f"{k}={m.get(k)}" for k in KEY_METRICS)


class ResearchLoop:
    def __init__(self, agent, dataset: Dataset, journal: Journal, cfg: LoopConfig):
        self.agent, self.ds, self.j, self.cfg = agent, dataset, journal, cfg

    # ---- context for Claude ------------------------------------------
    def _history_text(self) -> str:
        its = self.j.state["iterations"][-self.cfg.history_window:]
        if not its:
            return "No experiments yet. Start with a simple, well-understood baseline idea."
        lines = []
        for it in its:
            lines.append(
                f"#{it['n']} {it['name']} [{it.get('verdict', '?')}] hypothesis: {it['hypothesis']}\n"
                f"   params={it.get('best_params')} | IS: {_fmt(it.get('in_sample'))}\n"
                f"   OOS: {_fmt(it.get('out_of_sample'))} | score={it.get('score')}\n"
                f"   review: {it.get('summary', '')} next: {it.get('next_direction', '')}"
                + (f"\n   error: {it['error']}" if it.get("error") else ""))
        return "\n".join(lines)

    def _proposal_context(self, hints: list[str], repair: tuple[dict, str] | None) -> str:
        st = self.j.state
        board = "\n".join(f"  {i+1}. #{e['n']} {e['name']} OOS Sharpe {e['score']}" for i, e in enumerate(st["leaderboard"][:5])) or "  (empty)"
        lessons = "\n".join(f"- {l}" for l in st["lessons"]) or "(none yet)"
        parts = [
            self.ds.describe(),
            f"Iteration {st['iteration']} of {st['max_iterations']}.",
            f"## Leaderboard (out-of-sample Sharpe)\n{board}",
            f"## Lessons learned so far\n{lessons}",
            f"## Recent experiments\n{self._history_text()}",
        ]
        if hints:
            parts.append("## Guidance from the human supervisor (take it seriously)\n" + "\n".join(f"- {h}" for h in hints))
        if repair:
            prev, err = repair
            parts.append(f"## Your previous code for this iteration FAILED\nError:\n{err}\n\nCode:\n{prev['code']}\n"
                         "Fix the bug (you may keep the same hypothesis).")
        parts.append("Propose the next experiment.")
        return "\n\n".join(parts)

    def _review_context(self, proposal: dict, result: dict) -> str:
        if result.get("ok"):
            body = (f"Best in-sample params: {result['best_params']}\n"
                    f"In-sample: {json.dumps(result['in_sample'])}\n"
                    f"Out-of-sample: {json.dumps(result['out_of_sample'])}\n"
                    f"Full period: {json.dumps(result['full'])}\n"
                    f"Ranked score (OOS Sharpe, None if <8 trades): {score(result)}")
        else:
            body = f"The backtest failed: {result.get('error')}"
        return (f"{self.ds.describe()}\n\n## Experiment #{self.j.state['iteration']}: {proposal['strategy_name']}\n"
                f"Hypothesis: {proposal['hypothesis']}\nRationale: {proposal['rationale']}\n\nCode:\n{proposal['code']}\n\n"
                f"## Results\n{body}\n\n## Leaderboard top 3\n"
                + "\n".join(f"#{e['n']} {e['name']} {e['score']}" for e in self.j.state['leaderboard'][:3])
                + "\n\nWrite the report for this test and extract lessons that will help future iterations.")

    # ---- control -----------------------------------------------------
    def _check_control(self) -> bool:
        """Returns False if the run should stop. Blocks while paused."""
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

    # ---- main --------------------------------------------------------
    def run(self) -> None:
        j = self.j
        start = j.state["iteration"]
        j.update(status="running", max_iterations=start + self.cfg.iterations, model=getattr(self.agent, "model", "?"),
                 dataset=self.ds.describe())
        j.emit("session", {"dataset": self.ds.describe(), "model": j.state["model"]})
        for n in range(start + 1, start + self.cfg.iterations + 1):
            if not self._check_control():
                break
            j.update(iteration=n)
            try:
                self._iteration(n)
            except Exception as e:  # keep the loop alive; record and move on
                j.emit("error", f"Iteration {n} aborted: {type(e).__name__}: {e}")
                j.state["iterations"].append({"n": n, "name": "(aborted)", "hypothesis": "", "error": str(e),
                                              "verdict": "broken", "score": None})
                j.update()
        stopped = j.read_control().get("stop")
        j.update(status="stopped" if stopped else "finished", phase="idle")
        j.emit("session_end", {"best": j.state["leaderboard"][:1]})

    def _iteration(self, n: int) -> None:
        j = self.j
        hints = j.pop_hints()
        for h in hints:
            j.emit("hint", h)
        repair = None
        for attempt in range(self.cfg.repair_attempts + 1):
            j.set_phase("proposing", "Repairing code" if repair else "Designing next hypothesis")
            proposal = self.agent.propose(self._proposal_context(hints, repair))
            j.save(n, "proposal.json", proposal)
            j.save(n, "strategy.py", proposal["code"])
            j.update(current={"n": n, "name": proposal["strategy_name"], "hypothesis": proposal["hypothesis"],
                              "rationale": proposal["rationale"], "param_grid": proposal["param_grid"]})
            j.emit("hypothesis", proposal)

            j.set_phase("backtesting", f"Optimising on in-sample, testing out-of-sample (attempt {attempt+1})")
            t0 = time.time()
            result = run_backtest(proposal["code"], proposal["param_grid"], self.ds, j.iter_dir(n), n,
                                  self.cfg.cash, self.cfg.commission)
            if result.get("ok"):
                break
            j.emit("error", {"message": result.get("error"), "traceback": result.get("traceback")})
            repair = (proposal, (result.get("error") or "") + "\n" + (result.get("traceback") or ""))

        s = score(result)
        summary = {k: v for k, v in result.items() if k != "chart"}
        j.emit("result", {**summary, "score": s, "seconds": round(time.time() - t0, 1)})

        j.set_phase("reviewing", "Writing the report and extracting lessons")
        review = self.agent.review(self._review_context(proposal, result))
        j.save(n, "review.json", review)
        j.emit("review", review)

        record = {"n": n, "name": proposal["strategy_name"], "hypothesis": proposal["hypothesis"],
                  "best_params": result.get("best_params"), "in_sample": result.get("in_sample"),
                  "out_of_sample": result.get("out_of_sample"), "score": s,
                  "error": None if result.get("ok") else result.get("error"),
                  "has_report": bool(result.get("report")), **{k: review.get(k) for k in
                  ("verdict", "summary", "next_direction", "overfitting_risk")}}
        st = j.state
        st["iterations"].append(record)
        for l in review.get("lessons", []):
            if l not in st["lessons"]:
                st["lessons"].append(l)
                j.emit("lesson", l)
        st["lessons"] = st["lessons"][-self.cfg.max_lessons:]
        board = [r for r in st["iterations"] if r.get("score") is not None]
        st["leaderboard"] = [{"n": r["n"], "name": r["name"], "score": r["score"]}
                             for r in sorted(board, key=lambda r: r["score"], reverse=True)]
        j.update(current=None)
