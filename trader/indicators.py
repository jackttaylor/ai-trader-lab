"""Indicator helpers exposed to strategy code. Each takes array-likes and
returns numpy arrays, so they work inside `self.I(...)`."""
from __future__ import annotations

import numpy as np
import pandas as pd


def SMA(x, n):
    return pd.Series(x).rolling(int(n)).mean().to_numpy()


def EMA(x, n):
    return pd.Series(x).ewm(span=int(n), adjust=False).mean().to_numpy()


def STD(x, n):
    return pd.Series(x).rolling(int(n)).std().to_numpy()


def RSI(x, n=14):
    s = pd.Series(x)
    d = s.diff()
    up = d.clip(lower=0).ewm(alpha=1 / int(n), adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / int(n), adjust=False).mean()
    rs = up / dn.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).to_numpy()


def ATR(high, low, close, n=14):
    h, l, c = pd.Series(high), pd.Series(low), pd.Series(close)
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / int(n), adjust=False).mean().to_numpy()


def BBANDS(x, n=20, k=2.0):
    """Returns (upper, middle, lower)."""
    m, sd = SMA(x, n), STD(x, n)
    return m + k * sd, m, m - k * sd


def MACD(x, fast=12, slow=26, signal=9):
    """Returns (macd, signal, histogram)."""
    macd = EMA(x, fast) - EMA(x, slow)
    sig = EMA(np.nan_to_num(macd), signal)
    return macd, sig, macd - sig


def ROC(x, n):
    s = pd.Series(x)
    return (s / s.shift(int(n)) - 1).to_numpy() * 100


def DONCHIAN(high, low, n=20):
    """Returns (upper, lower) channel of the previous n bars."""
    return (pd.Series(high).rolling(int(n)).max().to_numpy(),
            pd.Series(low).rolling(int(n)).min().to_numpy())


def ZSCORE(x, n):
    s = pd.Series(x)
    return ((s - s.rolling(int(n)).mean()) / s.rolling(int(n)).std()).to_numpy()


ALL = {f.__name__: f for f in (SMA, EMA, STD, RSI, ATR, BBANDS, MACD, ROC, DONCHIAN, ZSCORE)}
