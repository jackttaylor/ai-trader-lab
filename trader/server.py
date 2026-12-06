"""Web server: launcher page + live dashboard. Reads the journal files; never blocks the loop."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import settings as site_settings
from .agent import PRICES
from .journal import Journal, latest_session
from .paper import PaperManager
from .sessions import Runner, SessionSpec, all_results, list_sessions, oos_equity, session_path

STATIC = Path(__file__).parent / "static"


class ControlIn(BaseModel):
    action: str  # pause | resume | stop


class HintIn(BaseModel):
    text: str


class PaperIn(BaseModel):
    session: str
    n: int
    symbol: str | None = None
    cash: float = 10_000
    poll_seconds: int | None = None


class StartIn(BaseModel):
    data: str = "SPY"
    start: str | None = None
    end: str | None = None
    interval: str = "1d"
    oos: float = 0.3
    iterations: int = 10
    max_cost: float | None = None
    model: str = "claude-sonnet-5-5"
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
    assets: list[str] = ["SPY", "QQQ", "GLD", "ISF.L", "EEM"]
    mode: str = "new"          # new | resume | seed
    sessions: list[str] = []   # resume: exactly one; seed: one or more


def _read_json(p: Path):
    """Read a JSON file the loop may be rewriting (Windows can briefly lock it)."""
    for attempt in range(10):
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (PermissionError, json.JSONDecodeError):
            time.sleep(0.05)
    return json.loads(p.read_text(encoding="utf-8"))


def create_app(runs_root: Path, runner: Runner | None = None) -> FastAPI:
    app = FastAPI(title="AI Trader Lab")
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    runner = runner or Runner(runs_root)
    app.state.runner = runner
    paper = PaperManager(runs_root)
    app.state.paper = paper

    @app.on_event("startup")
    def _resume_paper():
        try:
            paper.resume_all()
        except Exception:
            pass

    def sdir(session: str | None) -> Path:
        if session:
            try:
                return session_path(runs_root, session)
            except ValueError as e:
                raise HTTPException(404, str(e))
        p = latest_session(runs_root)
        if not p:
            raise HTTPException(404, "No sessions yet")
        return p

    # ---- pages ---------------------------------------------------------
    @app.get("/")
    def landing():
        return FileResponse(STATIC / "landing.html")

    @app.get("/settings")
    def settings_page():
        return FileResponse(STATIC / "settings.html")

    @app.get("/api/settings")
    def get_settings():
        return {"settings": site_settings.load(), "defaults": site_settings.DEFAULTS}

    @app.put("/api/settings")
    def put_settings(body: dict):
        return {"settings": site_settings.save(body)}

    @app.get("/dashboard")
    def dashboard():
        return FileResponse(STATIC / "index.html")

    # ---- launcher ------------------------------------------------------
    @app.get("/api/sessions")
    def sessions():
        return {"sessions": list_sessions(runs_root), "running": runner.session if runner.busy else None,
                "last_error": runner.error,
                "models": {m: {"input": p[0], "output": p[1]} for m, p in PRICES.items()}}

    @app.get("/api/overview")
    def overview(top: int = 10, curves: int = 3):
        rows = all_results(runs_root)
        ranked = sorted([r for r in rows if r["score"] is not None], key=lambda r: r["score"], reverse=True)[:top]
        eq = []
        for r in ranked[:curves]:
            e = oos_equity(runs_root, r["session"], r["n"])
            if e:
                eq.append({**r, **e})
        progress = [{"i": i + 1, "session": r["session"], "n": r["n"], "name": r["name"], "data": r["data"],
                     "sharpe": r["sharpe"], "ranked": r["score"] is not None} for i, r in enumerate(rows)]
        return {"top": ranked, "curves": eq, "progress": progress}

    @app.post("/api/start")
    def start(body: StartIn):
        spec = SessionSpec(**body.model_dump(exclude={"mode", "sessions"}))
        if body.mode == "resume":
            if len(body.sessions) != 1:
                raise HTTPException(400, "Pick exactly one session to continue")
            spec.resume = body.sessions[0]
        elif body.mode == "seed":
            if not body.sessions:
                raise HTTPException(400, "Pick at least one earlier session to build on")
            spec.seed = body.sessions
        try:
            sid = runner.start(spec)
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        except (ValueError, SystemExit) as e:
            raise HTTPException(400, str(e))
        except Exception as e:
            raise HTTPException(400, f"{type(e).__name__}: {e}")
        return {"session": sid}

    # ---- dashboard data -----------------------------------------------
    @app.get("/api/state")
    def state(session: str | None = None):
        p = sdir(session) / "state.json"
        return JSONResponse({**(_read_json(p) if p.exists() else {"status": "waiting"}), "session_id": p.parent.name})

    @app.get("/api/iterations/{n}")
    def iteration(n: int, session: str | None = None):
        d = sdir(session) / f"iter_{n:04d}"
        if not d.exists():
            raise HTTPException(404)
        out = {"n": n}
        for name in ("proposal", "result", "review", "validation"):
            p = d / f"{name}.json"
            out[name] = _read_json(p) if p.exists() else None
        out["has_report"] = (d / "report.html").exists()
        return out

    @app.get("/reports/{n}")
    def report(n: int, session: str | None = None):
        p = sdir(session) / f"iter_{n:04d}" / "report.html"
        if not p.exists():
            raise HTTPException(404, "No report for this iteration")
        return FileResponse(p, media_type="text/html")

    @app.get("/api/events")
    async def events(since: int = 0, session: str | None = None):
        path = sdir(session) / "events.jsonl"

        async def gen():
            pos, seq = 0, since
            while True:
                if path.exists():
                    with path.open("rb") as f:
                        f.seek(pos)
                        for raw in f:
                            if not raw.endswith(b"\n"):
                                break
                            pos += len(raw)
                            line = raw.decode("utf-8").rstrip("\r\n")
                            ev = json.loads(line)
                            if ev["seq"] > seq:
                                seq = ev["seq"]
                                yield f"id: {seq}\ndata: {line}\n\n"
                yield ": keepalive\n\n"
                await asyncio.sleep(0.5)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/validate/{n}")
    def validate(n: int, session: str | None = None):
        sid = sdir(session).name
        try:
            runner.validate(sid, n)
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        except Exception as e:
            raise HTTPException(400, f"{type(e).__name__}: {e}")
        return {"started": True}

    @app.post("/api/control")
    def control(c: ControlIn, session: str | None = None):
        j = Journal(sdir(session))
        if c.action == "pause":
            return j.write_control(paused=True)
        if c.action == "resume":
            return j.write_control(paused=False)
        if c.action == "stop":
            return j.write_control(stop=True, paused=False)
        raise HTTPException(400, "unknown action")

    @app.post("/api/hint")
    def hint(h: HintIn, session: str | None = None):
        j = Journal(sdir(session))
        c = j.read_control()
        hints = c.get("hints", []) + [h.text.strip()[:1000]]
        j.write_control(hints=hints)
        j.emit("hint_queued", h.text.strip()[:1000])
        return {"queued": len(hints)}

    # ---- paper trading ---------------------------------------------------
    @app.get("/paper")
    def paper_page():
        return FileResponse(STATIC / "paper.html")

    @app.get("/api/paper")
    def paper_list():
        return {"accounts": paper.list()}

    @app.get("/api/paper/{pid}")
    def paper_detail(pid: str):
        try:
            return paper.detail(pid)
        except ValueError as e:
            raise HTTPException(404, str(e))

    @app.post("/api/paper")
    def paper_start(body: PaperIn):
        cfg = site_settings.load()
        try:
            pid = paper.start(body.session, body.n, body.symbol or None, body.cash or cfg.get("paper_cash", 10_000),
                              body.poll_seconds or cfg.get("paper_poll_seconds") or None)
        except Exception as e:
            raise HTTPException(400, f"{type(e).__name__}: {e}")
        return {"id": pid}

    @app.post("/api/paper/{pid}/{action}")
    def paper_control(pid: str, action: str):
        try:
            if action == "stop":
                paper.stop(pid)
            elif action == "resume":
                paper.resume(pid)
            else:
                raise HTTPException(400, "unknown action")
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    return app
