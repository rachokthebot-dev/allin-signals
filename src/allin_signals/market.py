"""Daily prices from Yahoo, cached in SQLite. Prices are split/dividend adjusted."""
import datetime as dt

import pandas as pd
import yfinance as yf

START = "2019-01-01"   # a year before E0 so trailing windows exist


def _fetch(tickers: list[str]) -> pd.DataFrame:
    df = yf.download(tickers, start=START, auto_adjust=True, progress=False, group_by="ticker",
                     threads=True)
    rows = []
    for t in tickers:
        if t not in df.columns.get_level_values(0):
            continue
        sub = df[t][["Open", "Close"]].dropna()
        rows += [(t, d.strftime("%Y-%m-%d"), float(o), float(c)) for d, (o, c) in sub.iterrows()]
    return rows


def refresh(con, tickers: set[str]):
    """Refetch everything for stale or missing tickers (adjusted history shifts on dividends)."""
    today = dt.date.today().isoformat()
    have = dict(con.execute("SELECT ticker, max(date) FROM prices GROUP BY ticker").fetchall())
    stale = sorted(t for t in tickers if have.get(t, "") < (dt.date.today() - dt.timedelta(days=4)).isoformat())
    for i in range(0, len(stale), 50):
        batch = stale[i:i + 50]
        rows = _fetch(batch)
        con.executemany("DELETE FROM prices WHERE ticker=?", [(t,) for t in batch])
        con.executemany("INSERT OR REPLACE INTO prices VALUES (?,?,?,?)", rows)
    con.commit()
    return today


class Prices:
    """In-memory view: per ticker, a DataFrame indexed by date with open/close."""

    def __init__(self, con):
        df = pd.read_sql("SELECT * FROM prices", con, parse_dates=["date"])
        self.by = {t: g.set_index("date")[["open", "close"]].sort_index()
                   for t, g in df.groupby("ticker")}

    def has(self, t):
        return t in self.by

    def first_open_on_or_after(self, t, d):
        s = self.by[t]
        s = s[s.index >= pd.Timestamp(d)]
        return (s.index[0], s["open"].iloc[0]) if len(s) else (None, None)

    def close_on_or_before(self, t, d):
        s = self.by[t]
        s = s[s.index <= pd.Timestamp(d)]
        return (s.index[-1], s["close"].iloc[-1]) if len(s) else (None, None)

    def closes(self, t, start, end):
        s = self.by[t]["close"]
        return s[(s.index >= pd.Timestamp(start)) & (s.index <= pd.Timestamp(end))]


def entry_date(published: str) -> dt.date:
    """The Monday after the episode (trading then starts at that day's open)."""
    d = dt.date.fromisoformat(published)
    return d + dt.timedelta(days=7 - d.weekday())


def add_months(d: dt.date, months: int) -> dt.date:
    y, m = divmod(d.month - 1 + months, 12)
    return dt.date(d.year + y, m + 1, min(d.day, 28))
