"""Your own strategy code: paste a backtesting.py Strategy, backtest it, then paper trade it.

Pasted code goes through the same pipeline as Claude's: it becomes one iteration of a session
(new, or appended to an existing one), so the dashboard, validation suite and paper desk all work on it.
No API calls are made.

`prepare_code` accepts what people usually paste: a whole script from the backtesting.py docs, with
`from backtesting.test import SMA, GOOG`, a `Backtest(...)` call, `print(stats)` and `bt.plot()`.
It keeps imports, classes, functions and constants, drops the script lines, and points
`AgentStrategy` at your Strategy class (whatever you called it).
"""
from __future__ import annotations

import ast

from . import sandbox

STRATEGY_BASES = {"Strategy", "SignalStrategy", "TrailingStrategy"}
# imports that only matter to a standalone script; their names come from our own namespace instead
DROP_IMPORT_MODULES = {"backtesting.test", "yfinance", "matplotlib", "matplotlib.pyplot", "bokeh", "warnings", "talib"}
PROVIDED = {"SMA", "EMA", "STD", "RSI", "ATR", "BBANDS", "MACD", "ROC", "DONCHIAN", "ZSCORE",
            "crossover", "cross", "barssince", "resample_apply", "Strategy", "np", "pd", "math"}


class ManualAgent:
    """Stands in for Claude: hands the loop your code once. No API calls."""
    model = "manual (your code)"

    def __init__(self, proposal: dict):
        self.proposal = proposal

    def propose(self, context: str) -> dict:
        return dict(self.proposal)


def _base_name(b: ast.expr) -> str:
    if isinstance(b, ast.Name):
        return b.id
    if isinstance(b, ast.Attribute):
        return b.attr
    return ""


def _has_call(node: ast.AST) -> bool:
    """Top-level assignments with calls (bt = Backtest(...), stats = bt.run(), df = pd.read_csv(...)) are script lines."""
    return any(isinstance(n, ast.Call) for n in ast.walk(node))


def _number(v: ast.expr):
    if isinstance(v, ast.Constant) and isinstance(v.value, (int, float)) and not isinstance(v.value, bool):
        return v.value
    if isinstance(v, ast.UnaryOp) and isinstance(v.op, ast.USub) and isinstance(v.operand, ast.Constant) \
            and isinstance(v.operand.value, (int, float)):
        return -v.operand.value
    return None


def prepare_code(code: str) -> dict:
    """Clean pasted code into something the backtest worker can run.

    Returns {"code", "class_name", "params": [{"name", "default"}], "dropped": [str], "notes": [str]}.
    Raises sandbox.UnsafeCode with a readable message when it can't be used.
    """
    code = (code or "").replace("\r\n", "\n").replace("\t", "    ").strip("\n")
    if not code.strip():
        raise sandbox.UnsafeCode("Paste some strategy code first")
    if len(code) > 100_000:
        raise sandbox.UnsafeCode("Code is over 100 KB")
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        raise sandbox.UnsafeCode(f"SyntaxError line {e.lineno}: {e.msg}") from e
    lines = code.split("\n")

    keep, dropped, notes = [], [], []
    classes: dict[str, ast.ClassDef] = {}
    for node in tree.body:
        start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        seg = "\n".join(lines[start - 1:node.end_lineno])
        first = lines[start - 1].strip()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            mod = node.module if isinstance(node, ast.ImportFrom) else None
            mods = [mod] if mod is not None else [a.name for a in node.names]
            if any(m in DROP_IMPORT_MODULES or (m or "").split(".")[0] in {"yfinance", "matplotlib", "bokeh", "talib"}
                   for m in mods):
                dropped.append(first)
                missing = [a.asname or a.name for a in node.names if (a.asname or a.name) not in PROVIDED]
                if missing and mod == "backtesting.test":
                    notes.append(f"Ignored sample data import ({', '.join(missing)}); the data you pick here is used")
                continue
            keep.append(seg)
        elif isinstance(node, ast.ClassDef):
            classes[node.name] = node
            keep.append(seg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            keep.append(seg)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and not _has_call(node):
            keep.append(seg)
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue  # module docstring
        else:
            dropped.append(first + (" …" if node.end_lineno > start else ""))

    # pick the strategy: a class whose bases lead back to Strategy (last one wins, so helpers/base classes are fine)
    def is_strategy(name: str, seen=()) -> bool:
        c = classes.get(name)
        if not c or name in seen:
            return False
        return any(_base_name(b) in STRATEGY_BASES or is_strategy(_base_name(b), seen + (name,)) for b in c.bases)

    strategies = [n for n in classes if is_strategy(n)]
    if not strategies:
        raise sandbox.UnsafeCode("No Strategy class found. Define e.g. `class MyStrategy(Strategy):` "
                                 "with init() and next() methods")
    name = sandbox.CLASS_NAME if sandbox.CLASS_NAME in strategies else strategies[-1]
    if len(strategies) > 1:
        notes.append(f"Found {len(strategies)} Strategy classes; using {name}")

    # parameters = numeric class attributes of the chosen class and its local bases
    params, seen = [], set()
    chain = [name]
    while chain:
        c = classes.get(chain.pop(0))
        if not c:
            continue
        for st in c.body:
            targets = st.targets if isinstance(st, ast.Assign) else [st.target] if isinstance(st, ast.AnnAssign) else []
            val = getattr(st, "value", None)
            for t in targets:
                if isinstance(t, ast.Name) and t.id not in seen and val is not None and _number(val) is not None:
                    seen.add(t.id)
                    params.append({"name": t.id, "default": _number(val)})
        chain += [_base_name(b) for b in c.bases if _base_name(b) in classes]

    out = "\n\n".join(keep).rstrip() + "\n"
    if name != sandbox.CLASS_NAME:
        out += f"\n\n{sandbox.CLASS_NAME} = {name}\n"
    sandbox.check(out)
    return {"code": out, "class_name": name, "params": params, "dropped": dropped, "notes": notes}


def parse_values(text: str, default) -> list:
    """'10,20,30' or '10:50:10' (start:stop:step, inclusive) -> list of numbers. Blank -> []."""
    text = (text or "").strip()
    if not text:
        return []
    as_int = isinstance(default, int)
    conv = (lambda s: int(float(s))) if as_int else float
    if ":" in text:
        parts = [float(x) for x in text.split(":")]
        if len(parts) != 3 or parts[2] <= 0:
            raise ValueError(f"Range '{text}' must be start:stop:step")
        vals, v = [], parts[0]
        while v <= parts[1] + 1e-9 and len(vals) < 200:
            vals.append(conv(v)); v += parts[2]
    else:
        vals = [conv(x) for x in text.replace(" ", ",").split(",") if x.strip()]
    return sorted(set(vals))


def proposal(prepared: dict, name: str, grid: list[dict] | None) -> dict:
    return {"previous_verdict": "none", "previous_note": "", "lesson": "",
            "strategy_name": (name or prepared["class_name"]).strip()[:80],
            "hypothesis": "Your pasted code" + (f" ({len(grid)} param(s) optimised in-sample)" if grid else ", default params"),
            "code": prepared["code"], "param_grid": grid or [], "source": "manual"}
