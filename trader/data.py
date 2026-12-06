"""Market data loading.

Sources:
  builtin:GOOG | builtin:EURUSD | builtin:BTCUSD   sample data shipped with backtesting.py
  csv:/path/to/file.csv                            OHLCV csv with a date column first
  <TICKER> e.g. SPY, AAPL, BTC-USD                 downloaded with yfinance, cached in data_cache/
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

OHLCV = ["Open", "High", "Low", "Close", "Volume"]
CACHE_DIR = Path("data_cache")


@dataclass
class Dataset:
    name: str
    df: pd.DataFrame                 # research data the agent sees (in-sample + out-of-sample)
    split_index: int                 # first row of the out-of-sample segment
    holdout: pd.DataFrame | None = None  # final period the agent never sees; only validation touches it

    @property
    def full(self) -> pd.DataFrame:
        return self.df if self.holdout is None or self.holdout.empty else pd.concat([self.df, self.holdout])

    @property
    def in_sample(self) -> pd.DataFrame:
        return self.df.iloc[: self.split_index]

    @property
    def out_of_sample(self) -> pd.DataFrame:
        return self.df.iloc[self.split_index :]

    def describe(self) -> str:
        df = self.df
        is_, oos = self.in_sample, self.out_of_sample
        bh = lambda d: (d.Close.iloc[-1] / d.Close.iloc[0] - 1) * 100
        return (
            f"Dataset {self.name}: {len(df)} bars from {df.index[0].date()} to {df.index[-1].date()}. "
            f"In-sample: {len(is_)} bars ({is_.index[0].date()} to {is_.index[-1].date()}), buy & hold {bh(is_):.1f}%. "
            f"Out-of-sample: {len(oos)} bars ({oos.index[0].date()} to {oos.index[-1].date()}), buy & hold {bh(oos):.1f}%."
            + (f" A final holdout of {len(self.holdout)} later bars is hidden from you and used only to validate winners."
               if self.holdout is not None and len(self.holdout) else "")
        )


def _normalise(df: pd.DataFrame) -> pd.DataFrame:
    df = df.rename(columns={c: c.title() for c in df.columns})
    if "Adj Close" in df.columns:
        df = df.drop(columns=["Adj Close"])
    if "Volume" not in df.columns:
        df["Volume"] = 0
    df = df[OHLCV].dropna()
    df.index = pd.to_datetime(df.index)
    if getattr(df.index, "tz", None) is not None:
        df.index = df.index.tz_localize(None)
    return df.sort_index()


def load(source: str, start: str | None = None, end: str | None = None,
         interval: str = "1d", oos_fraction: float = 0.3, holdout_fraction: float = 0.15) -> Dataset:
    if source.startswith("builtin:"):
        import backtesting.test as bt_test
        df = getattr(bt_test, source.split(":", 1)[1]).copy()
    elif source.startswith("csv:"):
        df = pd.read_csv(source.split(":", 1)[1], index_col=0, parse_dates=True)
    else:
        df = _download(source, start, end, interval)
    df = _normalise(df)
    if start:
        df = df[df.index >= pd.Timestamp(start)]
    if end:
        df = df[df.index <= pd.Timestamp(end)]
    if len(df) < 300:
        raise ValueError(f"{source}: only {len(df)} bars, need at least 300")
    hold_n = int(len(df) * holdout_fraction) if holdout_fraction and holdout_fraction > 0 else 0
    research, holdout = (df.iloc[:-hold_n], df.iloc[-hold_n:]) if hold_n else (df, None)
    split = int(len(research) * (1 - oos_fraction))
    return Dataset(name=source, df=research, split_index=split, holdout=holdout)


def _download(ticker: str, start, end, interval) -> pd.DataFrame:
    CACHE_DIR.mkdir(exist_ok=True)
    cache = CACHE_DIR / f"{ticker}_{start}_{end}_{interval}.csv".replace(":", "-")
    if cache.exists():
        return pd.read_csv(cache, index_col=0, parse_dates=True)
    try:
        import yfinance as yf
    except ImportError as e:  # pragma: no cover
        raise SystemExit("pip install yfinance to download tickers") from e
    df = yf.download(ticker, start=start, end=end, interval=interval,
                     auto_adjust=True, progress=False, multi_level_index=False)
    if df.empty:
        raise ValueError(f"No data returned for {ticker}")
    df.to_csv(cache)
    return df
