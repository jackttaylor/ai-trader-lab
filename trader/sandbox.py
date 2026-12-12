"""Static checks for Claude-written strategy code.

This is a guard rail, not a security boundary: code also runs in a separate
process with a timeout and memory cap (see backtest.py). Run the lab on a
machine you're comfortable executing model-written Python on.
"""
from __future__ import annotations

import ast

ALLOWED_IMPORTS = {"numpy", "pandas", "math", "backtesting", "backtesting.lib", "statistics"}
BANNED_NAMES = {
    "eval", "exec", "compile", "open", "__import__", "globals", "locals", "vars",
    "getattr", "setattr", "delattr", "input", "breakpoint", "exit", "quit",
    "memoryview", "help", "os", "sys", "subprocess", "socket", "shutil", "pathlib",
}
CLASS_NAME = "AgentStrategy"


class UnsafeCode(ValueError):
    pass


def check(code: str) -> None:
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        raise UnsafeCode(f"SyntaxError: {e}") from e
    found_class = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name not in ALLOWED_IMPORTS:
                    raise UnsafeCode(f"import of '{a.name}' is not allowed")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "") not in ALLOWED_IMPORTS:
                raise UnsafeCode(f"import from '{node.module}' is not allowed")
        elif isinstance(node, ast.Name) and node.id in BANNED_NAMES:
            raise UnsafeCode(f"use of '{node.id}' is not allowed")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            raise UnsafeCode(f"dunder attribute access '{node.attr}' is not allowed")
        elif isinstance(node, ast.ClassDef) and node.name == CLASS_NAME:
            found_class = True
        elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == CLASS_NAME for t in node.targets):
            found_class = True  # pasted code: `AgentStrategy = MyStrategy`
    if not found_class:
        raise UnsafeCode(f"code must define `class {CLASS_NAME}(Strategy)`")
