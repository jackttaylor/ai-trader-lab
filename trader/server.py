"""Live dashboard server. Reads the journal files; never blocks the loop."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .journal import Journal

STATIC = Path(__file__).parent / "static"


class ControlIn(BaseModel):
    action: str  # pause | resume | stop


class HintIn(BaseModel):
    text: str


def _read_json(p: Path):
    """Read a JSON file the loop may be rewriting (Windows can briefly lock it)."""
    for attempt in range(10):
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (PermissionError, json.JSONDecodeError):
            time.sleep(0.05)
    return json.loads(p.read_text(encoding="utf-8"))


def create_app(session_dir: Path) -> FastAPI:
    app = FastAPI(title="AI Trader Lab")
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    def journal() -> Journal:
        return Journal(session_dir)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/state")
    def state():
        p = session_dir / "state.json"
        return JSONResponse(_read_json(p) if p.exists() else {"status": "waiting"})

    @app.get("/api/iterations/{n}")
    def iteration(n: int):
        d = session_dir / f"iter_{n:04d}"
        if not d.exists():
            raise HTTPException(404)
        out = {"n": n}
        for name in ("proposal", "result", "review"):
            p = d / f"{name}.json"
            out[name] = _read_json(p) if p.exists() else None
        out["has_report"] = (d / "report.html").exists()
        return out

    @app.get("/reports/{n}")
    def report(n: int):
        p = session_dir / f"iter_{n:04d}" / "report.html"
        if not p.exists():
            raise HTTPException(404, "No report for this iteration")
        return FileResponse(p, media_type="text/html")

    @app.get("/api/events")
    async def events(since: int = 0):
        path = session_dir / "events.jsonl"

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

    @app.post("/api/control")
    def control(c: ControlIn):
        j = journal()
        if c.action == "pause":
            return j.write_control(paused=True)
        if c.action == "resume":
            return j.write_control(paused=False)
        if c.action == "stop":
            return j.write_control(stop=True, paused=False)
        raise HTTPException(400, "unknown action")

    @app.post("/api/hint")
    def hint(h: HintIn):
        j = journal()
        c = j.read_control()
        hints = c.get("hints", []) + [h.text.strip()[:1000]]
        j.write_control(hints=hints)
        j.emit("hint_queued", h.text.strip()[:1000])
        return {"queued": len(hints)}

    return app
