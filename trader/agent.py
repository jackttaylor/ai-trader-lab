"""The research agent: Claude proposes a strategy, then reviews its results.

Two structured calls per iteration:
  propose() -> hypothesis + backtesting.py code + small parameter grid
  review()  -> written report of the test, lessons learned, next direction
Claude's summarised thinking is streamed into the journal so the dashboard
shows its reasoning live.
"""
from __future__ import annotations

import json
import random
import time
from typing import Callable

import anthropic

from .indicators import ALL as INDICATORS

DEFAULT_MODEL = "claude-opus-5-5"

PROPOSAL_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["strategy_name", "hypothesis", "rationale", "builds_on", "code", "param_grid"],
    "properties": {
        "strategy_name": {"type": "string", "description": "Short, descriptive, unique name"},
        "hypothesis": {"type": "string", "description": "One or two sentences: what market behaviour you expect to exploit and why"},
        "rationale": {"type": "string", "description": "How this follows from earlier results and lessons"},
        "builds_on": {"type": "array", "items": {"type": "integer"}, "description": "Iteration numbers this idea builds on"},
        "code": {"type": "string", "description": "Python source defining class AgentStrategy(Strategy)"},
        "param_grid": {
            "type": "array",
            "description": "Class attributes to optimise on in-sample data. Keep the grid small (<= 60 combinations).",
            "items": {
                "type": "object", "additionalProperties": False, "required": ["name", "values"],
                "properties": {"name": {"type": "string"}, "values": {"type": "array", "items": {"type": "number"}}},
            },
        },
    },
}

REVIEW_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "summary", "what_worked", "what_failed", "overfitting_risk", "lessons", "next_direction"],
    "properties": {
        "verdict": {"type": "string", "enum": ["promising", "inconclusive", "rejected", "broken"]},
        "summary": {"type": "string", "description": "Plain-English report of the test, 2-4 sentences, citing numbers"},
        "what_worked": {"type": "string"},
        "what_failed": {"type": "string"},
        "overfitting_risk": {"type": "string", "enum": ["low", "medium", "high"]},
        "lessons": {"type": "array", "items": {"type": "string"}, "description": "0-3 general, reusable lessons"},
        "next_direction": {"type": "string", "description": "What to try next and why"},
    },
}

SYSTEM_PROMPT = f"""You are an autonomous quantitative researcher running a disciplined research loop.
Each iteration you propose ONE trading strategy, it is backtested, and you review the evidence.
Your goal is a strategy with robust risk-adjusted performance on OUT-OF-SAMPLE data, not a
pretty in-sample curve.

## How strategies are written
Write Python for backtesting.py. Define exactly `class AgentStrategy(Strategy):`.
- Tunable parameters are class attributes (ints or floats), e.g. `fast = 10`.
- In `init(self)` wrap every indicator in `self.I(...)`, e.g. `self.ma = self.I(SMA, self.data.Close, self.fast)`.
- In `next(self)` trade with `self.buy()`, `self.sell()`, `self.position.close()`, optional `sl=`/`tp=`/`size=`.
  `size` is a fraction of equity if 0<size<1, otherwise whole units. Check `self.position` / `self.position.is_long`.
- Every `self.buy()` opens an ADDITIONAL trade even when already long (pyramiding). Guard entries with
  `if not self.position:` unless you deliberately want to scale in, and then cap it.
- Data: `self.data.Open/High/Low/Close/Volume` (numpy-like, `[-1]` is the current bar). `self.equity` is current equity.
- Already in scope (do not import): Strategy, np, pd, math, crossover, cross, barssince, resample_apply,
  and indicators {', '.join(sorted(INDICATORS))}.
  Signatures: SMA/EMA/STD/ROC/ZSCORE(x, n); RSI(x, n=14); ATR(high, low, close, n=14);
  BBANDS(x, n=20, k=2.0)->(upper, mid, lower); MACD(x, fast, slow, signal)->(macd, signal, hist);
  DONCHIAN(high, low, n)->(upper, lower).
- Only numpy/pandas/math may be imported. No file, network, or OS access.
- Never look ahead: only use data up to index -1.

## How you are evaluated
Parameters in `param_grid` are optimised for Sharpe on the in-sample segment (first ~70%), then frozen
and run on the unseen out-of-sample segment. The leaderboard ranks by out-of-sample Sharpe, and
strategies with fewer than 8 out-of-sample trades are not ranked. Commission is charged per trade.
Compare against buy & hold.

## Research discipline
- Each proposal tests one clear, falsifiable hypothesis. Say what you expect to see.
- Learn from history: do not repeat failed ideas; vary one thing at a time when refining a promising one,
  and explore a genuinely different family when progress stalls.
- Prefer few parameters and small grids; a large IS/OOS gap means overfitting.
- Be honest in reviews. A negative result is useful if it teaches something.
"""


class AgentError(RuntimeError):
    pass


class ClaudeAgent:
    def __init__(self, model: str = DEFAULT_MODEL, effort: str = "high",
                 on_thinking: Callable[[str], None] | None = None):
        self.client = anthropic.Anthropic()
        self.model = model
        self.effort = effort
        self.on_thinking = on_thinking or (lambda s: None)

    def _call(self, user: str, schema: dict) -> dict:
        buf = ""
        with self.client.beta.messages.stream(
            model=self.model,
            max_tokens=64000,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user}],
            thinking={"type": "adaptive", "display": "summarized"},
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        ) as stream:
            for event in stream:
                if event.type == "content_block_delta" and getattr(event.delta, "type", "") == "thinking_delta":
                    buf += event.delta.thinking
                    # flush on sentence/paragraph boundaries so the dashboard updates smoothly
                    if len(buf) > 160 or buf.endswith(("\n", ". ")):
                        self.on_thinking(buf)
                        buf = ""
            if buf:
                self.on_thinking(buf)
            msg = stream.get_final_message()
        if msg.stop_reason == "refusal":
            raise AgentError(f"Model declined: {getattr(msg, 'stop_details', None)}")
        if msg.stop_reason == "max_tokens":
            raise AgentError("Response hit max_tokens")
        text = "".join(b.text for b in msg.content if b.type == "text")
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise AgentError(f"Could not parse model output: {e}") from e

    def propose(self, context: str) -> dict:
        return self._call(context, PROPOSAL_SCHEMA)

    def review(self, context: str) -> dict:
        return self._call(context, REVIEW_SCHEMA)


# ---------------------------------------------------------------------------
# Offline agent for testing the pipeline and dashboard without an API key.
MOCK_STRATEGIES = [
    ("SMA trend cross", "Price trends persist; a fast MA crossing a slow MA marks a new trend.",
     """class AgentStrategy(Strategy):
    fast = 10
    slow = 40
    def init(self):
        self.f = self.I(SMA, self.data.Close, self.fast)
        self.s = self.I(SMA, self.data.Close, self.slow)
    def next(self):
        if crossover(self.f, self.s):
            self.position.close(); self.buy()
        elif crossover(self.s, self.f):
            self.position.close()
""", [{"name": "fast", "values": [5, 10, 20]}, {"name": "slow", "values": [30, 50, 100]}]),
    ("RSI mean reversion", "Short-term oversold dips revert in an uptrending asset.",
     """class AgentStrategy(Strategy):
    n = 14
    lo = 30
    hi = 60
    def init(self):
        self.rsi = self.I(RSI, self.data.Close, self.n)
    def next(self):
        if not self.position and self.rsi[-1] < self.lo:
            self.buy()
        elif self.position and self.rsi[-1] > self.hi:
            self.position.close()
""", [{"name": "lo", "values": [25, 30, 35]}, {"name": "hi", "values": [55, 65, 75]}]),
    ("Donchian breakout with ATR stop", "Breakouts above the prior N-day high start trends; ATR stops cap losses.",
     """class AgentStrategy(Strategy):
    n = 20
    k = 2.0
    def init(self):
        self.up, self.dn = self.I(DONCHIAN, self.data.High, self.data.Low, self.n)
        self.atr = self.I(ATR, self.data.High, self.data.Low, self.data.Close, 14)
    def next(self):
        if not self.position and self.data.Close[-1] >= self.up[-2]:
            self.buy(sl=self.data.Close[-1] - self.k * self.atr[-1])
        elif self.position and self.data.Close[-1] <= self.dn[-2]:
            self.position.close()
""", [{"name": "n", "values": [20, 40, 55]}, {"name": "k", "values": [1.5, 2.0, 3.0]}]),
    ("Bollinger squeeze reversion", "Closes below the lower band overshoot and revert to the mean.",
     """class AgentStrategy(Strategy):
    n = 20
    k = 2.0
    def init(self):
        self.u, self.m, self.l = self.I(BBANDS, self.data.Close, self.n, self.k)
    def next(self):
        c = self.data.Close[-1]
        if not self.position and c < self.l[-1]:
            self.buy()
        elif self.position and c > self.m[-1]:
            self.position.close()
""", [{"name": "n", "values": [15, 20, 30]}, {"name": "k", "values": [1.5, 2.0, 2.5]}]),
]


class MockAgent:
    """Cycles through canned strategies and fakes streaming reasoning."""
    model = "mock"

    def __init__(self, on_thinking: Callable[[str], None] | None = None, delay: float = 0.15):
        self.on_thinking = on_thinking or (lambda s: None)
        self.delay = delay
        self.i = 0

    def _think(self, lines):
        for line in lines:
            self.on_thinking(line + "\n")
            time.sleep(self.delay)

    def propose(self, context: str) -> dict:
        name, hyp, code, grid = MOCK_STRATEGIES[self.i % len(MOCK_STRATEGIES)]
        self.i += 1
        self._think(["Reading the experiment journal and lessons so far.",
                     f"Considering a {name.lower()} approach.", hyp,
                     "Keeping the parameter grid small to limit overfitting."])
        return {"strategy_name": name, "hypothesis": hyp,
                "rationale": "Mock agent: cycling through classic strategy families.",
                "builds_on": [], "code": code, "param_grid": grid}

    def review(self, context: str) -> dict:
        self._think(["Comparing in-sample and out-of-sample metrics.", "Checking against buy & hold."])
        verdict = random.choice(["promising", "inconclusive", "rejected"])
        return {"verdict": verdict, "summary": "Mock review of the backtest.", "what_worked": "-",
                "what_failed": "-", "overfitting_risk": "medium",
                "lessons": [f"Mock lesson from iteration {self.i}."], "next_direction": "Try another family."}
