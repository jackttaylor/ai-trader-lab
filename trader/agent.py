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

DEFAULT_MODEL = "claude-sonnet-5-5"

# USD per million tokens: (input, output, cache read). Cache writes are billed at 1.25x input.
PRICES = {
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-fable-5-2": (8.0, 40.0, 0.20),
    "claude-opus-5": (5.0, 25.0, 0.50),
}

# One call per iteration: Claude judges the previous run (in a sentence, citing numbers)
# and proposes the next one. Keeping prose fields short is the main cost lever.
PROPOSAL_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["previous_verdict", "previous_note", "lesson", "strategy_name", "hypothesis", "code", "param_grid"],
    "properties": {
        "previous_verdict": {"type": "string", "enum": ["promising", "inconclusive", "rejected", "broken", "none"],
                             "description": "Verdict on the most recent experiment, 'none' if there is none"},
        "previous_note": {"type": "string", "description": "<= 30 words on the most recent experiment, citing its numbers. Empty if none."},
        "lesson": {"type": "string", "description": "<= 20 words: one new reusable lesson, or empty"},
        "strategy_name": {"type": "string", "description": "<= 6 words"},
        "hypothesis": {"type": "string", "description": "<= 30 words: what you expect and why"},
        "code": {"type": "string", "description": "Python source defining class AgentStrategy(Strategy). No comments or docstrings."},
        "param_grid": {
            "type": "array",
            "description": "Class attributes to optimise in-sample. <= 3 params, <= 40 combinations.",
            "items": {
                "type": "object", "additionalProperties": False, "required": ["name", "values"],
                "properties": {"name": {"type": "string"}, "values": {"type": "array", "items": {"type": "number"}}},
            },
        },
    },
}

SYSTEM_PROMPT = f"""You are an autonomous quantitative researcher in a propose -> backtest -> learn loop.
Each turn: judge the latest experiment from its numbers, then propose ONE new strategy.
Goal: robust risk-adjusted performance on OUT-OF-SAMPLE data.

Be terse. Every text field has a word limit; cite numbers, not adjectives. Code has no comments.

## Writing strategies (backtesting.py)
Define exactly `class AgentStrategy(Strategy):`.
- Tunable parameters are class attributes, e.g. `fast = 10`.
- In `init` wrap indicators in `self.I(...)`, e.g. `self.ma = self.I(SMA, self.data.Close, self.fast)`.
- In `next` use `self.buy()`, `self.sell()`, `self.position.close()`, optional `sl=`/`tp=`/`size=` (0<size<1 = fraction of equity).
- Every `self.buy()` opens an ADDITIONAL trade even when already long (pyramiding). Guard entries with
  `if not self.position:` unless you deliberately want to scale in, and then cap it.
- Data: `self.data.Open/High/Low/Close/Volume`, `[-1]` is the current bar. Never look ahead.
- In scope (do not import): Strategy, np, pd, math, crossover, cross, barssince, resample_apply,
  {', '.join(sorted(INDICATORS))}.
  SMA/EMA/STD/ROC/ZSCORE(x, n); RSI(x, n=14); ATR(high, low, close, n=14); BBANDS(x, n, k)->(upper, mid, lower);
  MACD(x, fast, slow, signal)->(macd, signal, hist); DONCHIAN(high, low, n)->(upper, lower).
- Only numpy/pandas/math may be imported. No file, network or OS access.

## Evaluation
`param_grid` is optimised for Sharpe on the in-sample ~70%, then frozen and run on the unseen out-of-sample 30%.
Leaderboard = OOS Sharpe; < 8 OOS trades = unranked. Commission is charged. Compare with buy & hold.
A big IS/OOS gap means overfitting. Do not repeat failed ideas; refine winners one change at a time;
switch family when stuck. Prefer few parameters.
"""


class AgentError(RuntimeError):
    pass


def cost_usd(model: str, usage) -> float:
    pin, pout, pcache = PRICES.get(model, PRICES[DEFAULT_MODEL])
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    return (usage.input_tokens * pin + cache_write * pin * 1.25 + cache_read * pcache
            + usage.output_tokens * pout) / 1e6


class ClaudeAgent:
    def __init__(self, model: str = DEFAULT_MODEL, effort: str = "low", max_tokens: int = 12000,
                 on_usage: Callable[[dict], None] | None = None):
        self.client = anthropic.Anthropic()
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.on_usage = on_usage or (lambda u: None)

    def _call(self, user: str, schema: dict) -> dict:
        with self.client.beta.messages.stream(
            model=self.model,
            max_tokens=self.max_tokens,
            # the system prompt is identical every call, so it is cached
            system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            # thinking can't be switched off on current models; low effort keeps it short.
            # "omitted" = we don't download the reasoning text (it is billed the same either way).
            thinking={"type": "adaptive", "display": "omitted"},
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        ) as stream:
            msg = stream.get_final_message()
        u = msg.usage
        self.on_usage({
            "model": msg.model, "input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
            "cache_read_tokens": getattr(u, "cache_read_input_tokens", 0) or 0,
            "cache_write_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0,
            "cost_usd": round(cost_usd(self.model, u), 5),
        })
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
    """Cycles through canned strategies; no API calls."""
    model = "mock"

    def __init__(self, on_usage: Callable[[dict], None] | None = None, delay: float = 0.3):
        self.on_usage = on_usage or (lambda u: None)
        self.delay = delay
        self.i = 0

    def propose(self, context: str) -> dict:
        time.sleep(self.delay)
        name, hyp, code, grid = MOCK_STRATEGIES[self.i % len(MOCK_STRATEGIES)]
        first = self.i == 0
        self.i += 1
        self.on_usage({"model": "mock", "input_tokens": 2500, "output_tokens": 600,
                       "cache_read_tokens": 0, "cache_write_tokens": 0, "cost_usd": 0.0})
        return {"previous_verdict": "none" if first else random.choice(["promising", "inconclusive", "rejected"]),
                "previous_note": "" if first else "Mock note on the previous run.",
                "lesson": "" if first else f"Mock lesson {self.i}.",
                "strategy_name": name, "hypothesis": hyp, "code": code, "param_grid": grid}
