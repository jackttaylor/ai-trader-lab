"""Creating, continuing and listing research sessions (shared by the CLI and the launcher page)."""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .agent import DEFAULT_MODEL
from .journal import Journal

SESSION_RE = re.compile(r"^[\w.\-]+$")


@dataclass
class SessionSpec:
    data: str = "builtin:GOOG"
    start: str | None = None
    end: str | None = None
    interval: str = "1d"
    oos: float = 0.3
    iterations: int = 10
    max_cost: float | None = None
    model: str = DEFAULT_MODEL
    effort: str = "low"
    max_tokens: int = 12000
    mock: bool = False
    cash: float = 100_000
    commission: float = 0.001
    history_window: int = 15
    repair_attempts: int = 1
    holdout: float = 0.15
    spread_bps: float = 2.0
    slippage_bps: float = 2.0
    validate_top: int = 3
    wf_windows: int = 5
    assets: list[str] = field(default_factory=lambda: ["SPY", "QQQ", "GLD", "ISF.L", "EEM"])
    resume: str | None = None                       # continue this session (same data, same history)
    seed: list[str] = field(default_factory=list)   # new session that learns from these sessions


def session_path(root: Path, sid: str) -> Path:
    if not SESSION_RE.match(sid or ""):
        raise ValueError(f"Bad session id: {sid!r}")
    p = root / sid
    if not (p / "state.json").exists():
        raise ValueError(f"No such session: {sid}")
    return p


def _read_state(p: Path) -> dict:
    try:
        return json.loads((p / "state.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def list_sessions(root: Path) -> list[dict]:
    if not root.exists():
        return []
    out = []
    for p in root.iterdir():
        st = _read_state(p) if (p / "state.json").exists() else None
        if not st:
            continue
        cfg = st.get("config") or {}
        board = st.get("leaderboard") or []
        out.append({
            "id": p.name,
            "updated_at": st.get("updated_at") or (p / "state.json").stat().st_mtime,
            "status": st.get("status"),
            "data": cfg.get("data") or (st.get("dataset") or "").split(":")[0].replace("Dataset ", ""),
            "start": cfg.get("start"), "end": cfg.get("end"), "interval": cfg.get("interval"),
            "model": st.get("model"),
            "iterations": len(st.get("iterations") or []),
            "best": board[0] if board else None,
            "lessons": len(st.get("lessons") or []),
            "cost_usd": (st.get("usage") or {}).get("cost_usd", 0),
        })
    return sorted(out, key=lambda s: s["updated_at"], reverse=True)


def _gather_prior(root: Path, sids: list[str], max_rows: int = 12, max_lessons: int = 15) -> tuple[list, list]:
    """Best results and lessons from earlier sessions, for a new session to build on."""
    rows, lessons = [], []
    for sid in sids:
        st = _read_state(session_path(root, sid))
        data = (st.get("config") or {}).get("data") or "?"
        for it in st.get("iterations") or []:
            if it.get("score") is not None:
                rows.append({"session": sid, "data": data, "n": it["n"], "name": it["name"],
                             "best_params": it.get("best_params"), "score": it["score"],
                             "out_of_sample": it.get("out_of_sample"), "in_sample": it.get("in_sample")})
        for l in st.get("lessons") or []:
            if l not in lessons:
                lessons.append(l)
    rows.sort(key=lambda r: r["score"], reverse=True)
    return rows[:max_rows], lessons[-max_lessons:]


def prepare(root: Path, spec: SessionSpec, agent=None):
    """Build the journal, dataset, agent and loop for a spec. Returns (session_path, loop)."""
    from . import data
    from .agent import ClaudeAgent, MockAgent
    from .loop import LoopConfig, ResearchLoop

    if spec.resume:
        path = session_path(root, spec.resume)
        prev = _read_state(path).get("config") or {}
        # a continued session must keep its original data so results stay comparable
        for k in ("data", "start", "end", "interval", "oos", "holdout"):
            if k in prev:
                setattr(spec, k, prev[k])
        if "holdout" not in prev:  # sessions created before holdouts existed used all data for research
            spec.holdout = 0.0
    else:
        path = root / time.strftime("%Y%m%d-%H%M%S")
        while path.exists():
            time.sleep(1); path = root / time.strftime("%Y%m%d-%H%M%S")

    ds = data.load(spec.data, spec.start, spec.end, spec.interval, spec.oos, spec.holdout)  # raises on a bad ticker
    j = Journal(path)
    j.write_control(paused=False, stop=False, hints=[])
    j.update(config={k: v for k, v in asdict(spec).items() if k != "resume"})
    if spec.seed and not spec.resume:
        prior, lessons = _gather_prior(root, spec.seed)
        j.update(prior=prior, prior_sessions=spec.seed, lessons=lessons)
        j.emit("control", f"Seeded from {len(spec.seed)} earlier session(s): {len(prior)} results, {len(lessons)} lessons")

    holder = {}
    on_usage = lambda u: holder["loop"].record_usage(u)
    if agent is None:
        agent = MockAgent(on_usage) if spec.mock else ClaudeAgent(spec.model, spec.effort, spec.max_tokens, on_usage)
    loop = holder["loop"] = ResearchLoop(agent, ds, j, LoopConfig(
        iterations=spec.iterations, cash=spec.cash, commission=spec.commission, max_cost=spec.max_cost,
        history_window=spec.history_window, repair_attempts=spec.repair_attempts, spread_bps=spec.spread_bps,
        slippage_bps=spec.slippage_bps, validate_top=spec.validate_top, wf_windows=spec.wf_windows,
        assets=tuple(a.strip() for a in spec.assets if a.strip())))
    return path, loop


class Runner:
    """Runs at most one loop at a time in a background thread (used by the launcher page)."""

    def __init__(self, root: Path):
        self.root = root
        self.thread: threading.Thread | None = None
        self.session: str | None = None
        self.error: str | None = None

    @property
    def busy(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def validate(self, sid: str, n: int) -> None:
        if self.busy:
            raise RuntimeError(f"{self.session} is busy. Wait for it to finish or stop it first.")
        loop = loop_for_validation(self.root, sid)
        self.session, self.error = sid, None

        def target():
            prev_status = loop.j.state.get("status")
            try:
                loop.j.update(status="running")
                loop.validate(n)
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"
                loop.j.emit("error", f"Validation failed: {self.error}")
            finally:
                loop.j.update(status=prev_status if prev_status != "running" else "finished", phase="idle")

        self.thread = threading.Thread(target=target, daemon=True, name=f"validate-{sid}-{n}")
        self.thread.start()

    def start(self, spec: SessionSpec, agent=None, after=None) -> str:
        """Start a loop in the background. `agent` overrides Claude (e.g. ManualAgent for pasted code);
        `after(loop)` runs once the loop has finished."""
        if self.busy:
            raise RuntimeError(f"Session {self.session} is still running. Stop it first.")
        path, loop = prepare(self.root, spec, agent)
        self.session, self.error = path.name, None

        def target():
            try:
                loop.run()
                if after:
                    after(loop)
            except Exception as e:  # surface on the launcher page
                self.error = f"{type(e).__name__}: {e}"
                loop.j.update(status="crashed")
                loop.j.emit("error", self.error)

        self.thread = threading.Thread(target=target, daemon=True, name=f"loop-{path.name}")
        self.thread.start()
        return path.name


def all_results(root: Path) -> list[dict]:
    """Every iteration of every session, oldest session first (for leaderboards and progress charts)."""
    rows = []
    for sess in sorted(list_sessions(root), key=lambda x: x["id"]):
        st = _read_state(root / sess["id"])
        for it in st.get("iterations") or []:
            o = it.get("out_of_sample") or {}
            rows.append({"session": sess["id"], "data": sess["data"], "n": it.get("n"), "name": it.get("name"),
                         "score": it.get("score"), "sharpe": o.get("sharpe"), "return_pct": o.get("return_pct"),
                         "buy_hold_pct": o.get("buy_hold_pct"), "max_dd_pct": o.get("max_dd_pct"),
                         "trades": o.get("trades"), "verdict": it.get("verdict"), "validation": it.get("validation")})
    return rows


def oos_equity(root: Path, sid: str, n: int) -> dict | None:
    """Out-of-sample equity and buy & hold for one iteration, both indexed to 100 at the split."""
    p = session_path(root, sid) / f"iter_{n:04d}" / "result.json"
    if not p.exists():
        return None
    r = json.loads(p.read_text(encoding="utf-8"))
    if not r.get("ok"):
        return None
    split = r["split_time"]
    def index(series):
        seg = [pt for pt in series if pt["time"] >= split and pt["value"] is not None]
        if not seg:
            return []
        base = seg[0]["value"]
        return [{"time": pt["time"], "value": round(pt["value"] / base * 100, 2)} for pt in seg]
    return {"equity": index(r["chart"]["equity"]), "buy_hold": index(r["chart"]["buy_hold"])}


def loop_for_validation(root: Path, sid: str):
    """A ResearchLoop bound to an existing session, for on-demand validation (no agent, no config changes)."""
    from . import data
    from .loop import LoopConfig, ResearchLoop

    path = session_path(root, sid)
    cfg = {**asdict(SessionSpec()), **(_read_state(path).get("config") or {})}
    if "holdout" not in (_read_state(path).get("config") or {}):
        cfg["holdout"] = 0.0
    ds = data.load(cfg["data"], cfg["start"], cfg["end"], cfg["interval"], cfg["oos"], cfg["holdout"])
    return ResearchLoop(None, ds, Journal(path), LoopConfig(
        cash=cfg["cash"], commission=cfg["commission"], spread_bps=cfg["spread_bps"], slippage_bps=cfg["slippage_bps"],
        wf_windows=cfg["wf_windows"], assets=tuple(cfg["assets"])))
