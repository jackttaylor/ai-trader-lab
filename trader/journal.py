"""Everything the agent does is written to disk under runs/<session>/ so the
dashboard (or you, with `cat`) can see it at any moment.

  state.json         current phase, hypothesis, leaderboard, lessons
  events.jsonl       append-only stream of everything (reasoning, results, errors)
  control.json       pause / resume / stop / human hints written by the dashboard
  iter_0001/         proposal.json, strategy.py, result.json, report.html, review.json
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

_lock = threading.RLock()
_seqs: dict[str, int] = {}  # per events file, shared by every Journal object in this process


def _atomic_write(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    for attempt in range(20):  # Windows: replace fails while a reader has the file open
        try:
            tmp.replace(path)
            return
        except PermissionError:
            time.sleep(0.05)
    tmp.replace(path)


class Journal:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.events_path = root / "events.jsonl"
        self.state_path = root / "state.json"
        self.control_path = root / "control.json"
        key = str(self.events_path.resolve())
        with _lock:
            if key not in _seqs:
                _seqs[key] = sum(1 for _ in self.events_path.open(encoding="utf-8")) if self.events_path.exists() else 0
        self._key = key
        self.state = json.loads(self.state_path.read_text(encoding="utf-8")) if self.state_path.exists() else {
            "status": "idle", "phase": "idle", "iteration": 0, "max_iterations": 0,
            "current": None, "leaderboard": [], "lessons": [], "iterations": [],
            "started_at": time.time(),
        }

    # ---- events -------------------------------------------------------
    def emit(self, type_: str, data: dict | str | None = None, iteration: int | None = None) -> None:
        with _lock:
            _seqs[self._key] += 1
            ev = {"seq": _seqs[self._key], "ts": time.time(), "type": type_,
                  "iteration": iteration if iteration is not None else self.state.get("iteration"),
                  "data": data}
            with self.events_path.open("a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(ev, default=str) + "\n")

    # ---- state --------------------------------------------------------
    def update(self, **kw) -> None:
        with _lock:
            self.state.update(kw)
            self.state["updated_at"] = time.time()
            _atomic_write(self.state_path, self.state)

    def set_phase(self, phase: str, detail: str = "") -> None:
        self.update(phase=phase, phase_detail=detail)
        self.emit("phase", {"phase": phase, "detail": detail})

    def iter_dir(self, n: int) -> Path:
        d = self.root / f"iter_{n:04d}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def save(self, n: int, name: str, data) -> None:
        p = self.iter_dir(n) / name
        if isinstance(data, str):
            p.write_text(data, encoding="utf-8")
        else:
            _atomic_write(p, data)

    # ---- control (written by the dashboard) ---------------------------
    def read_control(self) -> dict:
        for attempt in range(5):
            try:
                return json.loads(self.control_path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return {}
            except (PermissionError, json.JSONDecodeError):
                time.sleep(0.05)
        return {}

    def write_control(self, **kw) -> dict:
        with _lock:
            c = self.read_control()
            c.update(kw)
            _atomic_write(self.control_path, c)
            return c

    def pop_hints(self) -> list[str]:
        with _lock:
            c = self.read_control()
            hints = c.pop("hints", [])
            if hints:
                _atomic_write(self.control_path, c)
            return hints


def latest_session(base: Path) -> Path | None:
    if not base.exists():
        return None
    sessions = sorted([p for p in base.iterdir() if (p / "state.json").exists()],
                      key=lambda p: (p / "state.json").stat().st_mtime)
    return sessions[-1] if sessions else None
