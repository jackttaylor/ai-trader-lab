"""Paper trading: follow a strategy on live prices with fake money.

Every poll the account fetches recent bars, asks the strategy (frozen params, in a subprocess) what
exposure it wants now, and trades the fake account toward it, paying spread, slippage and commission.
Nothing here talks to a broker.

Live mode polls Yahoo Finance. Sessions built on builtin:/csv: data have no live feed, so they run in
replay mode: one bar of the hidden holdout period per poll (a quick offline demo, not live data).
State lives in runs/paper/<id>/state.json and survives restarts.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from .backtest import _launch
from .data import _normalise, load
from .journal import _atomic_write as atomic_write_json
from .sessions import SessionSpec, _read_state, session_path

YF_PERIOD = {"1m": "7d", "2m": "60d", "5m": "60d", "15m": "60d", "30m": "60d", "60m": "730d", "90m": "60d",
             "1h": "730d", "1d": "5y", "5d": "10y", "1wk": "10y", "1mo": "max"}
AUTO_POLL = {"1m": 60, "2m": 60, "5m": 120, "15m": 300, "30m": 300, "60m": 600, "90m": 600, "1h": 600}
MAX_BARS = 1500
MAX_POINTS = 5000
REBALANCE_MIN = 0.1   # ignore exposure changes smaller than 10% of equity (avoids churn)


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_live(symbol: str, interval: str) -> pd.DataFrame:
    import yfinance as yf
    df = yf.download(symbol, period=YF_PERIOD.get(interval, "2y"), interval=interval, auto_adjust=True,
                     progress=False, multi_level_index=False)
    if df is None or df.empty:
        raise ValueError(f"No live data for {symbol} ({interval})")
    return _normalise(df).iloc[-MAX_BARS:]


class PaperAccount:
    def __init__(self, path: Path):
        self.path = path
        self.state = json.loads((path / "state.json").read_text(encoding="utf-8"))
        self.code = (path / "strategy.py").read_text(encoding="utf-8")
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self._replay: pd.DataFrame | None = None

    # ------------------------------------------------------------ state
    def save(self, **kw) -> None:
        self.state.update(kw)
        atomic_write_json(self.path / "state.json", self.state)

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    # ------------------------------------------------------------ data
    def bars(self) -> pd.DataFrame | None:
        s = self.state
        if s["mode"] == "live":
            return fetch_live(s["symbol"], s["interval"])
        if self._replay is None:
            ds = load(s["symbol"], s.get("start"), s.get("end"), s["interval"], 0.3, s.get("holdout") or 0.15)
            self._replay = ds.full
            s.setdefault("replay_cursor", len(ds.df))
        cur = s["replay_cursor"]
        if cur > len(self._replay):
            return None  # replay finished
        self.state["replay_cursor"] = cur + 1
        return self._replay.iloc[max(0, cur - MAX_BARS):cur]

    # ------------------------------------------------------------ one poll
    def tick(self) -> None:
        s = self.state
        df = self.bars()
        if df is None:
            self.save(status="finished", note="Replay reached the end of the holdout period")
            self.stop_event.set()
            return
        key = f"{df.index[-1]}|{df.Close.iloc[-1]}"
        if key == s.get("last_bar_key"):
            self.save(last_tick=now_iso())  # market closed or no new price: nothing to decide
            return
        df.to_pickle(self.path / "bars.pkl")
        res = _launch("trader.paper_worker", {"code": self.code, "params": s["params"],
                                              "data_path": str((self.path / "bars.pkl").resolve()),
                                              "out_path": str((self.path / "signal.json").resolve())},
                      self.path / "job.json", self.path / "signal.json", 180)
        (self.path / "signal.json").unlink(missing_ok=True)
        if not res.get("ok"):
            raise RuntimeError(res.get("error", "strategy failed"))
        price, target = res["price"], res["exposure"]
        if s.get("start_price") is None:
            s["start_price"] = price
        equity = s["cash"] + s["qty"] * price
        want_qty = target * equity / price
        current = s["qty"] * price / equity if equity > 0 else 0
        flipped = (target > 0) != (current > 0) or (target < 0) != (current < 0)
        if abs(target - current) >= REBALANCE_MIN or (flipped and abs(target - current) > 1e-6):
            trade = want_qty - s["qty"]
            side = 1 if trade > 0 else -1
            fill = price * (1 + side * (s["spread_bps"] / 2 + s["slippage_bps"]) / 1e4)
            fee = abs(trade * fill) * s["commission"]
            s["cash"] -= trade * fill + fee
            s["qty"] = want_qty
            s["fills"].append({"time": res["time"], "at": now_iso(), "side": "BUY" if side > 0 else "SELL",
                               "qty": round(abs(trade), 4), "price": round(fill, 4), "fee": round(fee, 2),
                               "exposure": target})
            s["fills"] = s["fills"][-500:]
        equity = s["cash"] + s["qty"] * price
        t = int(pd.Timestamp(res["time"]).timestamp()) if s["mode"] == "replay" else int(time.time())
        pts = s["equity"]
        point = {"time": t, "value": round(equity, 2), "bh": round(s["cash_start"] * price / s["start_price"], 2)}
        if pts and pts[-1]["time"] >= t:
            pts[-1] = {**point, "time": pts[-1]["time"]}
        else:
            pts.append(point)
        s["equity"] = pts[-MAX_POINTS:]
        self.save(last_tick=now_iso(), last_bar_key=key, last_bar=res["time"], last_price=price,
                  target_exposure=target, error=None)

    # ------------------------------------------------------------ thread
    def run(self) -> None:
        self.save(status="running")
        while not self.stop_event.is_set():
            try:
                self.tick()
            except Exception as e:
                self.save(error=f"{type(e).__name__}: {e}"[:400], last_tick=now_iso())
            self.stop_event.wait(self.state["poll_seconds"])
        if self.state.get("status") == "running":
            self.save(status="stopped")

    def start(self) -> None:
        if self.running:
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self.run, daemon=True, name=f"paper-{self.path.name}")
        self.thread.start()


def summary(s: dict) -> dict:
    eq = s["equity"][-1]["value"] if s.get("equity") else s["cash_start"]
    bh = s["equity"][-1]["bh"] if s.get("equity") else s["cash_start"]
    return {k: s.get(k) for k in ("id", "session", "n", "name", "symbol", "interval", "mode", "status", "started",
                                  "last_tick", "last_bar", "last_price", "target_exposure", "error", "poll_seconds",
                                  "cash_start", "note", "grade")} | {
        "equity": round(eq, 2), "return_pct": round((eq / s["cash_start"] - 1) * 100, 2),
        "buy_hold_pct": round((bh / s["cash_start"] - 1) * 100, 2), "fills": len(s.get("fills") or []),
        "position_value": round(s["qty"] * (s.get("last_price") or 0), 2)}


class PaperManager:
    def __init__(self, runs_root: Path):
        self.runs_root = runs_root
        self.root = runs_root / "paper"
        self.accounts: dict[str, PaperAccount] = {}
        self.lock = threading.Lock()

    def _get(self, pid: str) -> PaperAccount:
        if pid not in self.accounts:
            p = self.root / pid
            if not (p / "state.json").exists() or "/" in pid or "\\" in pid or pid.startswith("."):
                raise ValueError(f"No such paper account: {pid}")
            self.accounts[pid] = PaperAccount(p)
        return self.accounts[pid]

    def list(self) -> list[dict]:
        out = []
        if self.root.exists():
            for p in sorted(self.root.iterdir(), reverse=True):
                try:
                    a = self._get(p.name)
                    out.append(summary(a.state) | {"alive": a.running})
                except Exception:
                    continue
        return out

    def detail(self, pid: str) -> dict:
        a = self._get(pid)
        return summary(a.state) | {"alive": a.running, "equity_curve": a.state["equity"],
                                   "fills_list": a.state["fills"][-200:], "params": a.state["params"],
                                   "qty": a.state["qty"], "cash": a.state["cash"]}

    def start(self, session: str, n: int, symbol: str | None = None, cash: float = 10_000,
              poll_seconds: int | None = None) -> str:
        spath = session_path(self.runs_root, session)
        st = _read_state(spath)
        cfg = {**SessionSpec().__dict__, **(st.get("config") or {})}
        it = next((x for x in st.get("iterations") or [] if x.get("n") == n), None)
        if not it or not it.get("out_of_sample"):
            raise ValueError(f"Iteration {n} has no finished backtest")
        proposal = json.loads((spath / f"iter_{n:04d}" / "proposal.json").read_text(encoding="utf-8"))
        symbol = (symbol or cfg["data"]).strip()
        mode = "replay" if symbol.startswith(("builtin:", "csv:")) else "live"
        interval = cfg.get("interval") or "1d"
        poll = int(poll_seconds) if poll_seconds else (1 if mode == "replay" else AUTO_POLL.get(interval, 900))
        with self.lock:
            pid = time.strftime("%Y%m%d-%H%M%S") + f"-{session[-6:]}-{n}"
            path = self.root / pid
            path.mkdir(parents=True, exist_ok=False)
        (path / "strategy.py").write_text(proposal["code"], encoding="utf-8")
        state = {"id": pid, "session": session, "n": n, "name": it.get("name"), "symbol": symbol, "interval": interval,
                 "mode": mode, "params": it.get("best_params") or {}, "status": "starting", "started": now_iso(),
                 "poll_seconds": max(1, poll), "cash_start": float(cash), "cash": float(cash), "qty": 0.0,
                 "start_price": None, "spread_bps": cfg.get("spread_bps", 2.0), "slippage_bps": cfg.get("slippage_bps", 2.0),
                 "commission": cfg.get("commission", 0.001), "start": cfg.get("start"), "end": cfg.get("end"),
                 "holdout": cfg.get("holdout", 0.15), "grade": (it.get("validation") or {}).get("grade"),
                 "equity": [], "fills": [], "error": None}
        atomic_write_json(path / "state.json", state)
        a = PaperAccount(path)
        self.accounts[pid] = a
        a.start()
        return pid

    def stop(self, pid: str) -> None:
        a = self._get(pid)
        a.stop_event.set()
        a.save(status="stopped")

    def resume(self, pid: str) -> None:
        a = self._get(pid)
        if a.state.get("status") == "finished":
            raise ValueError("This replay has finished")
        a.start()

    def resume_all(self) -> None:
        """Restart accounts that were running when the server last stopped."""
        for row in self.list():
            if row["status"] == "running" and not row["alive"]:
                self._get(row["id"]).start()
