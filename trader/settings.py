"""Site-wide settings, saved to settings.json in the folder you run from."""
from __future__ import annotations

import json
from pathlib import Path

PATH = Path("settings.json")

DEFAULTS: dict = {
    # appearance
    "theme": "graphite",          # graphite | glass | field | osint
    "density": "comfortable",     # comfortable | compact
    "font_scale": 1.0,            # 0.9 - 1.3
    # charts
    "marker_labels": "auto",      # auto | always | never
    "log_scale": False,
    "show_buy_hold": True,
    "follow_latest": True,        # dashboard jumps to each new run
    # time
    "clock": "local",             # local | utc
    # server / CLI
    "auto_open_browser": True,
    "port": 8765,
    # paper trading
    "paper_cash": 10000,
    "paper_poll_seconds": 0,      # 0 = auto from the bar interval (1d: 15 min, 1h: 10 min, 5m: 2 min)
    # launcher defaults
    "launch": {
        "data": "SPY", "start": "2005-01-01", "end": "", "interval": "1d", "oos": 0.3,
        "model": "claude-sonnet-5-5", "effort": "low", "max_tokens": 12000, "history_window": 15,
        "repair_attempts": 1, "iterations": 10, "max_cost": 2, "cash": 100000, "commission": 0.001,
        "holdout": 0.15, "validate_top": 3, "spread_bps": 2, "slippage_bps": 2, "wf_windows": 5,
        "assets": "SPY, QQQ, GLD, ISF.L, EEM",
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        if k in base:
            out[k] = _merge(base[k], v) if isinstance(base[k], dict) and isinstance(v, dict) else v
    return out


def load() -> dict:
    try:
        return _merge(DEFAULTS, json.loads(PATH.read_text(encoding="utf-8")))
    except (FileNotFoundError, json.JSONDecodeError):
        return json.loads(json.dumps(DEFAULTS))


def save(new: dict) -> dict:
    merged = _merge(load(), new)
    PATH.write_text(json.dumps(merged, indent=2), encoding="utf-8")
    return merged
