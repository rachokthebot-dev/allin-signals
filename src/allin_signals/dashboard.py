"""Book dashboard: positions plus everything that produced them. One self-contained HTML file.

Every position links back to its episode, quote, score breakdown (as it stood on the day),
threshold, sizing, entry/stop/exit rules, price path and later events.
"""
import datetime as dt
import json
from pathlib import Path

import numpy as np

from . import market, portfolio
from .config import ANALYSIS_START, BENCHMARK, DATA, TRAIN_END, themes
from .score import BORROW

TEMPLATE = Path(__file__).with_name("dashboard_template.html")


def tier_cuts(con) -> tuple[float, float]:
    """Watch from the 60th percentile, Act from the 80th, of training-window scores."""
    v = [r[0] for r in con.execute(
        "SELECT c.ex_ante FROM claims c JOIN episodes e ON e.id=c.episode_id WHERE c.first_claim_id IS NULL"
        " AND c.ex_ante IS NOT NULL AND e.published BETWEEN ? AND ?", (ANALYSIS_START, TRAIN_END))]
    if not v:
        return float("inf"), float("inf")
    return float(np.percentile(v, 60)), float(np.percentile(v, 80))


def tier(score, cuts):
    if score is None:
        return "Repeat"
    return "Act" if score >= cuts[1] else "Watch" if score >= cuts[0] else "Ignore"


def _series(s, step=1):
    return [[d.strftime("%Y-%m-%d"), round(float(v), 4)] for d, v in list(s.items())[::step]]


def position_detail(con, px, p, today, cuts):
    c = con.execute("SELECT c.*, e.title, e.published FROM claims c JOIN episodes e ON e.id=c.episode_id"
                    " WHERE c.id=?", (p["claim_id"],)).fetchone()
    sign = 1 if p["side"] == "long" else -1
    end = p["exit_date"] or today.isoformat()
    last_d, last_px = (p["exit_date"], p["exit_px"]) if p["exit_date"] else \
        [(d.date().isoformat(), float(v)) for d, v in [px.close_on_or_before(p["instrument"], today)]][0]
    years = (dt.date.fromisoformat(last_d) - dt.date.fromisoformat(p["entry_date"])).days / 365.25
    pnl = pnl_abs = None
    if p["entry_px"]:
        borrow = BORROW * years if sign < 0 else 0
        pnl_abs = sign * (last_px / p["entry_px"] - 1) - borrow
        bench = p["bench"] or BENCHMARK
        if bench == "CASH":
            pnl = pnl_abs                                                      # the bet: vs cash
        else:
            _, s0 = px.first_open_on_or_after(bench, p["entry_date"])
            _, s1 = px.close_on_or_before(bench, last_d)
            pnl = sign * ((last_px / p["entry_px"] - 1) - (s1 / s0 - 1)) - borrow   # the bet: vs SPY
    start = dt.date.fromisoformat(p["entry_date"]) - dt.timedelta(days=90)
    path = px.closes(p["instrument"], start, min(dt.date.fromisoformat(end) + dt.timedelta(days=30), today))
    stop = portfolio.stop_level(px, p["instrument"], p["entry_date"], p["bench"] or BENCHMARK)
    stop_px = None            # the stop is relative to SPY, so it has no fixed price level
    related = [dict(date=r["published"], speaker=r["speaker"], direction=r["direction"], claim=r["claim"],
                    repeat=r["first_claim_id"] is not None)
               for r in con.execute(
                   "SELECT c.*, e.published FROM claims c JOIN episodes e ON e.id=c.episode_id"
                   " WHERE e.published>? AND e.published<=? AND c.id<>?", (c["published"], end, c["id"]))
               if portfolio.instrument(r, px) == p["instrument"]]
    thr = portfolio.threshold(con)
    cap = portfolio.LONG_CAP if p["side"] == "long" else portfolio.SHORT_CAP
    events = [{"date": p["entry_date"], "what": f"Opened {p['side']} {p['instrument']} at "
                                                + (f"{p['entry_px']:.2f}" if p["entry_px"] else "next open (pending)")}]
    for note in (p["note"] or "").split("; "):
        if note:
            events.append({"date": note.split()[1], "what": note[0].upper() + note[1:]})
    if p["exit_date"]:
        events.append({"date": p["exit_date"], "what": f"Closed at {p['exit_px']:.2f} ({p['exit_reason'] or 'due'})"})
    theme = themes().get(c["theme"]) if c["theme"] else None
    return {
        "id": p["id"], "instrument": p["instrument"], "side": p["side"], "weight": p["weight"],
        "bench": p["bench"] or BENCHMARK,
        "entry_date": p["entry_date"], "entry_px": p["entry_px"], "exit_due": p["exit_due"],
        "exit_date": p["exit_date"], "exit_px": p["exit_px"], "exit_reason": p["exit_reason"],
        "last_date": last_d, "last_px": last_px, "pnl": pnl, "pnl_abs": pnl_abs, "stop": stop, "stop_px": stop_px,
        "source": {"episode": c["title"], "published": c["published"], "speaker": c["speaker"], "ts": c["ts"],
                   "quote": c["quote"], "claim": c["claim"], "signal_type": c["signal_type"],
                   "theme": c["theme"], "theme_about": theme["about"] if theme else None,
                   "theme_etf": theme["etf"] if theme else None, "tickers": json.loads(c["tickers"]),
                   "horizon_months": c["horizon_months"], "specificity": c["specificity"]},
        "score": json.loads(c["ex_ante_why"]) if c["ex_ante_why"] else {"score": c["ex_ante"]},
        "tier": tier(c["ex_ante"], cuts), "threshold": thr, "cuts": cuts,
        "sizing": {"cap": cap, "score": c["ex_ante"], "threshold": thr, "weight": p["weight"]},
        "path": _series(path), "related": related, "events": events,
    }


def book_data(con, px, book, today, cuts):
    ps = con.execute("SELECT * FROM positions WHERE book=? ORDER BY entry_date", (book,)).fetchall()
    nav = portfolio.nav(con, book, today)
    alloc = portfolio.allocation([p for p in ps if p["exit_date"] is None])
    return {"positions": [position_detail(con, px, p, today, cuts) for p in ps], "allocation": alloc,
            "nav": [] if nav.empty else [[d.strftime("%Y-%m-%d"), round(float(r.nav), 4), round(float(r.spy), 4),
                                          round(float(r.standalone), 4)]
                                         for d, r in list(nav.iloc[::3].iterrows()) + [(nav.index[-1], nav.iloc[-1])]],
            "start": portfolio.BOOK_STARTS[book]}


def recent_episodes(con, cuts, n=6):
    out = []
    for ep in con.execute("SELECT * FROM episodes WHERE is_weekly=1 AND status='extracted'"
                          " ORDER BY published DESC LIMIT ?", (n,)):
        calls = [{"speaker": c["speaker"], "direction": c["direction"], "claim": c["claim"], "quote": c["quote"],
                  "ts": c["ts"], "theme": c["theme"], "tickers": json.loads(c["tickers"]), "score": c["ex_ante"],
                  "tier": tier(c["ex_ante"], cuts) if c["first_claim_id"] is None else "Repeat",
                  "why": json.loads(c["ex_ante_why"]) if c["ex_ante_why"] else None}
                 for c in con.execute("SELECT * FROM claims WHERE episode_id=? ORDER BY ex_ante DESC NULLS LAST, ts",
                                      (ep["id"],))]
        out.append({"published": ep["published"], "title": ep["title"], "calls": calls})
    return out


BOOK_LABELS = {"inception": "Since Dec 2023 (replayed weekly)", "live": "Start today",
               "year": "Started a year ago",
               "backtest": "Held-out replay (2025→)"}


def build(con, today: dt.date | None = None, books=("live", "backtest"), dest: Path | None = None,
          links: list | None = None) -> Path:
    today = today or dt.date.today()
    px = market.Prices(con)
    cuts = tier_cuts(con)
    gate_f, params_f = DATA / "gate.json", DATA / "params.json"
    data = {
        "generated": dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "benchmark": BENCHMARK,
        "gate": json.loads(gate_f.read_text()) if gate_f.exists() else None,
        "params": json.loads(params_f.read_text()) if params_f.exists() else None,
        "rules": {"long_cap": portfolio.LONG_CAP, "short_cap": portfolio.SHORT_CAP, "max_open": portfolio.MAX_OPEN,
                  "hold": portfolio.DEFAULT_HOLD_MONTHS, "stop_sigmas": portfolio.STOP_SIGMAS,
                  "stop_floor": portfolio.STOP_FLOOR, "borrow": BORROW, "train_end": TRAIN_END},
        "cuts": cuts,
        "books": {b: book_data(con, px, b, today, cuts) for b in books},
        "book_labels": {b: BOOK_LABELS[b] for b in books},
        "episodes": recent_episodes(con, cuts),
        "links": links or [],
    }
    html = TEMPLATE.read_text().replace("/*DATA*/null", json.dumps(data, default=float).replace("</", "<\\/"))
    dest = dest or DATA / "reports" / "dashboard.html"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(html)
    return dest
