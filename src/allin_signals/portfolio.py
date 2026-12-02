"""Paper portfolio. Rules are fixed in advance; nothing here looks at future prices.

- A call qualifies if its ex-ante score is in the top 20% of training-window calls.
- Entry at the open on the Monday after the episode. Exit at the close on the due date
  (stated horizon, default 6 months for the portfolio).
- Maintenance after every episode (rule-based, no discretion):
  * reversal: a later opposite call on the same instrument, by the same speaker or one that
    itself clears the bar, closes the position at that episode's Monday open;
  * reaffirmation: the same speaker repeating the view extends the exit date from that Monday;
  * stop: falling behind SPY by more than 2x the instrument's 3-month volatility relative to
    SPY (floor 5%) closes the position at that day's close.
- Construction: SPY core + tilts. The book is 100% SPY plus each position's return relative to
  SPY times its weight, so it beats SPY exactly when the calls add value. (User decision 2026-12-02.)
- Size: half the cap at the threshold, rising to the full cap at twice the threshold.
  Longs capped at 10%, shorts at 5%, at most 15 open positions, gross exposure <= 100%.
- Shorts pay 1%/yr borrow. AAPL is never traded.
"""
import datetime as dt
import json

import numpy as np
import pandas as pd

from . import market
from .config import BENCHMARK, EXCLUDED_TICKERS, TRAIN_END, themes
from .score import BORROW

LONG_CAP, SHORT_CAP, MAX_OPEN, GROSS_MAX = 0.10, 0.05, 15, 1.0
DEFAULT_HOLD_MONTHS = 6
STOP_SIGMAS, STOP_FLOOR = 2.0, 0.05
BACKTEST_START = "2025-01-01"   # held-out window
LIVE_START = "2026-12-04"       # first live decision: the 2026-12-04 episode; earlier ones are never traded live
INCEPTION_START = "2023-12-01"  # the oldest episode in scope; replayed week by week with the same rules
BOOK_STARTS = {"inception": INCEPTION_START, "backtest": BACKTEST_START, "live": LIVE_START}


def threshold(con) -> float:
    v = [r[0] for r in con.execute(
        "SELECT c.ex_ante FROM claims c JOIN episodes e ON e.id=c.episode_id"
        " WHERE c.first_claim_id IS NULL AND c.ex_ante IS NOT NULL AND e.published<=?", (TRAIN_END,))]
    return float(np.percentile(v, 80)) if v else float("inf")


def instrument(claim, px) -> str | None:
    tickers = [t for t in json.loads(claim["tickers"]) if px.has(t)]
    etf = themes()[claim["theme"]]["etf"] if claim["theme"] else None
    pick = tickers[0] if claim["specificity"] == "ticker" and tickers else (etf or
                                                                             (tickers[0] if tickers else None))
    return None if pick in EXCLUDED_TICKERS else pick


def _close_due(con, book, px, as_of: dt.date):
    for p in con.execute("SELECT * FROM positions WHERE book=? AND exit_date IS NULL AND exit_due<=?",
                         (book, as_of.isoformat())).fetchall():
        d, c = px.close_on_or_before(p["instrument"], p["exit_due"])
        if d is not None:
            _close(con, p["id"], d.date().isoformat(), c, "due")


def _close(con, pid, date, price, reason):
    con.execute("UPDATE positions SET exit_date=?, exit_px=?, exit_reason=? WHERE id=?",
                (date, price, reason, pid))


def stop_level(px, inst: str, entry_date: str) -> float:
    """Relative stop: 2x the 3-month volatility of the instrument vs SPY before entry, floor 5%."""
    d = dt.date.fromisoformat(entry_date)
    a = px.closes(inst, d - dt.timedelta(days=91), d)
    b = px.closes(BENCHMARK, d - dt.timedelta(days=91), d).reindex(a.index).ffill()
    rel = (np.log(a).diff() - np.log(b).diff()).dropna()
    sigma = float(rel.std() * np.sqrt(63)) if len(rel) > 20 else 0.0
    return STOP_SIGMAS * max(sigma if sigma == sigma else 0.0, STOP_FLOOR)


def relative_path(px, inst: str, start, end, entry_px: float):
    """Position return minus SPY's over the same days (the bet each call actually makes)."""
    path = px.closes(inst, start, end)
    if not len(path):
        return path
    spy = px.closes(BENCHMARK, start, end).reindex(path.index).ffill()
    _, spy0 = px.first_open_on_or_after(BENCHMARK, start)
    return (path / entry_px - 1) - (spy / spy0 - 1)


def _stops(con, book, px, as_of: dt.date):
    for p in con.execute("SELECT * FROM positions WHERE book=? AND exit_date IS NULL AND entry_px IS NOT NULL",
                         (book,)).fetchall():
        sign = 1 if p["side"] == "long" else -1
        rel = relative_path(px, p["instrument"], p["entry_date"],
                            min(as_of, dt.date.fromisoformat(p["exit_due"])), p["entry_px"])
        if not len(rel):
            continue
        lim = stop_level(px, p["instrument"], p["entry_date"])
        hit = rel[sign * rel <= -lim]
        if len(hit):
            _, c = px.close_on_or_before(p["instrument"], hit.index[0])
            _close(con, p["id"], hit.index[0].date().isoformat(), float(c),
                   f"stop: {lim * 100:.0f}% behind SPY")


def _maintain(con, book, px, ep, entry: dt.date, thr: float) -> None:
    """Apply this episode's calls (originals and repeats) to the open positions."""
    calls = con.execute("SELECT * FROM claims WHERE episode_id=?", (ep["id"],)).fetchall()
    for c in calls:
        inst = instrument(c, px)
        if not inst:
            continue
        for p in con.execute("SELECT p.*, c.speaker AS opener FROM positions p JOIN claims c ON c.id=p.claim_id"
                             " WHERE p.book=? AND p.exit_date IS NULL AND p.instrument=?", (book, inst)).fetchall():
            if p["entry_date"] >= entry.isoformat():
                continue                                  # opened this same week
            same_speaker = c["speaker"] == p["opener"]
            if c["direction"] != p["side"] and (same_speaker or (c["ex_ante"] or 0) >= thr):
                d, o = px.first_open_on_or_after(inst, entry)
                if d is not None:
                    _close(con, p["id"], d.date().isoformat(), float(o),
                           f"reversed: {c['speaker']} {ep['published']}")
            elif c["direction"] == p["side"] and same_speaker:
                hold = c["horizon_months"] if c["horizon_months"] != 12 else DEFAULT_HOLD_MONTHS
                new_due = market.add_months(entry, hold).isoformat()
                if new_due > p["exit_due"]:
                    con.execute("UPDATE positions SET exit_due=?, note=COALESCE(note || '; ', '') || ? WHERE id=?",
                                (new_due, f"extended {ep['published']} by {c['speaker']}", p["id"]))


def _fill_entries(con, book, px):
    for p in con.execute("SELECT * FROM positions WHERE book=? AND entry_px IS NULL", (book,)).fetchall():
        d, o = px.first_open_on_or_after(p["instrument"], p["entry_date"])
        if d is not None:
            con.execute("UPDATE positions SET entry_px=? WHERE id=?", (o, p["id"]))


def run(con, book: str, today: dt.date | None = None) -> list[int]:
    """Replay (backtest) or advance (live) the book. Returns ids of newly opened positions."""
    today = today or dt.date.today()
    start = BOOK_STARTS[book]
    if book != "live":                       # replays are rebuilt from scratch; live only ever advances
        con.execute("DELETE FROM positions WHERE book=?", (book,))
        con.execute("DELETE FROM skips WHERE book=?", (book,))
    px = market.Prices(con)
    thr = threshold(con)
    eps = con.execute("SELECT id, published FROM episodes WHERE is_weekly=1 AND status='extracted'"
                      " AND published>=? ORDER BY published", (start,)).fetchall()
    opened = []
    for ep in eps:
        entry = market.entry_date(ep["published"])
        if entry > today + dt.timedelta(days=7):
            break
        _close_due(con, book, px, entry)
        _stops(con, book, px, entry)
        _maintain(con, book, px, ep, entry, thr)
        claims = con.execute("SELECT * FROM claims WHERE episode_id=? AND first_claim_id IS NULL"
                             " AND ex_ante>=? ORDER BY ex_ante DESC", (ep["id"], thr)).fetchall()
        taken: dict[str, str] = {}                       # instrument -> side taken this episode
        def skip(c, why):
            con.execute("INSERT OR REPLACE INTO skips VALUES (?,?,?)", (book, c["id"], why))
        for c in claims:                                  # highest score first
            inst = instrument(c, px)
            if not inst:
                skip(c, "no tradable instrument"); continue
            if inst in taken and taken[inst] != c["direction"]:
                skip(c, f"conflicts with a higher-scored {taken[inst]} call on {inst} this week"); continue
            open_ = con.execute("SELECT instrument, side, weight FROM positions WHERE book=?"
                                " AND exit_date IS NULL", (book,)).fetchall()
            if any(o["instrument"] == inst and o["side"] == c["direction"] for o in open_):
                skip(c, f"already {c['direction']} {inst}"); continue
            if len(open_) >= MAX_OPEN:
                skip(c, f"book full ({MAX_OPEN} open positions)"); continue
            cap = LONG_CAP if c["direction"] == "long" else SHORT_CAP
            w = min(cap, cap * c["ex_ante"] / (2 * thr))
            w = min(w, GROSS_MAX - sum(o["weight"] for o in open_))
            if w < 0.01:
                skip(c, "gross exposure limit reached"); continue
            taken[inst] = c["direction"]
            hold = c["horizon_months"] if c["horizon_months"] != 12 else DEFAULT_HOLD_MONTHS
            cur = con.execute(
                "INSERT OR IGNORE INTO positions (book,claim_id,instrument,side,weight,entry_date,exit_due)"
                " VALUES (?,?,?,?,?,?,?)",
                (book, c["id"], inst, c["direction"], round(w, 4), entry.isoformat(),
                 market.add_months(entry, hold).isoformat()))
            if cur.rowcount:
                opened.append(cur.lastrowid)
        _fill_entries(con, book, px)
    _close_due(con, book, px, today)
    _fill_entries(con, book, px)
    _stops(con, book, px, today)
    con.commit()
    return opened


def nav(con, book: str, today: dt.date | None = None) -> pd.DataFrame:
    """Daily value (start = 1.0, no compounding) of three things on one axis:
    nav        = SPY core + tilts: 100% SPY plus each position's return relative to SPY x its weight
    standalone = the positions alone, unheld capital in cash (the original construction, for comparison)
    spy        = SPY buy and hold
    """
    today = today or dt.date.today()
    px = market.Prices(con)
    ps = con.execute("SELECT * FROM positions WHERE book=? AND entry_px IS NOT NULL", (book,)).fetchall()
    start = BOOK_STARTS[book]
    spy = px.closes(BENCHMARK, start, today)
    idx = spy.index
    if not len(idx):
        return pd.DataFrame()
    tilt = pd.Series(0.0, index=idx)
    alone = pd.Series(0.0, index=idx)
    for p in ps:
        sign = 1 if p["side"] == "long" else -1
        end = p["exit_date"] or today.isoformat()
        path = px.closes(p["instrument"], p["entry_date"], end)
        if not len(path):
            continue
        if p["exit_px"] is not None:
            path = path.copy()
            path.iloc[-1] = p["exit_px"]
        years = (path.index - path.index[0]).days / 365.25
        borrow = BORROW * years if sign < 0 else 0
        absolute = sign * (path / p["entry_px"] - 1) - borrow
        sp = px.closes(BENCHMARK, p["entry_date"], end).reindex(path.index).ffill()
        _, spy0 = px.first_open_on_or_after(BENCHMARK, p["entry_date"])
        relative = sign * ((path / p["entry_px"] - 1) - (sp / spy0 - 1)) - borrow
        # 0 before entry; after exit the realized result carries forward.
        tilt += p["weight"] * relative.reindex(idx).ffill().fillna(0.0)
        alone += p["weight"] * absolute.reindex(idx).ffill().fillna(0.0)
    spy_n = spy / spy.iloc[0]
    return pd.DataFrame({"nav": spy_n + tilt, "standalone": 1 + alone, "spy": spy_n})
