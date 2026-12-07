"""Score claims against prices.

Two scores per claim:
- realized: how the call actually did (excess return over its benchmark, in units of the
  instrument's volatility, scaled by contrarianism, conviction and specificity).
- ex_ante: what we'd have predicted on the day, from the speaker's track record up to that
  day plus contrarianism, conviction, specificity, reaction and stake. Only this one may be
  used to rank calls, pick positions or pass the validation gate.
"""
import datetime as dt
import json
import math
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from . import market
from .config import ANALYSIS_START, BENCHMARK, HOSTS, TRAIN_END, themes

CATEGORY = {
    **dict.fromkeys(["megacap_tech", "software_saas", "semiconductors", "cybersecurity",
                     "speculative_growth", "robotics_automation", "space", "media_comms"], "tech"),
    **dict.fromkeys(["fintech_payments", "big_banks", "regional_banks", "bitcoin", "ethereum"],
                    "finance_crypto"),
    **dict.fromkeys(["broad_us_market", "long_treasuries", "us_dollar", "gold",
                     "commodities_inflation", "small_caps", "china", "emerging_markets", "europe",
                     "housing", "real_estate"], "macro"),
    **dict.fromkeys(["oil_gas", "clean_energy", "nuclear_uranium", "utilities_power"], "energy"),
    **dict.fromkeys(["biotech", "healthcare", "defense", "ev_autos", "retail_consumer",
                     "industrials_reshoring"], "other"),
}
CONVICTION_W = {1: 0.75, 2: 1.0, 3: 1.25}
SPECIFICITY_W = {"theme": 0.9, "sector": 1.0, "ticker": 1.1}
BORROW = 0.01            # per year, charged on shorts
REPEAT_WINDOW = 180      # days: same speaker+theme+direction inside this is a repeat
CONTRARIAN_FULL = 0.30   # 30% relative move against the call -> full x2 bonus


@dataclass
class Params:
    base: float = 0.25           # prior edge for a speaker with no record
    shrink: float = 5.0          # pseudo-calls pulling a track record toward 0
    reaction: dict = field(default_factory=lambda: {"agree": 1.0, "mixed": 1.0,
                                                    "disagree": 1.0, "none": 1.0})
    stake: float = 1.0           # multiplier when the speaker owns it
    use_contrarian: bool = True


def speaker_group(name: str) -> str:
    return name if name in HOSTS else "Guest"


def category(theme: str | None) -> str:
    return CATEGORY.get(theme, "single_stock")


# ---------- repeats ----------

def dedupe(con):
    rows = con.execute("SELECT c.id, c.speaker, c.theme, c.tickers, c.direction, e.published FROM claims c"
                       " JOIN episodes e ON e.id=c.episode_id ORDER BY e.published, c.ts").fetchall()
    last: dict[tuple, tuple[int, dt.date]] = {}
    updates = []
    for r in rows:
        # A repeat is the same speaker restating the same view; other speakers get their own credit.
        key = (r["speaker"], r["theme"] or ",".join(json.loads(r["tickers"])),
               r["direction"])
        d = dt.date.fromisoformat(r["published"])
        prev = last.get(key)
        if prev and (d - prev[1]).days <= REPEAT_WINDOW:
            updates.append((prev[0], r["id"]))
            last[key] = (prev[0], d)           # keep the window rolling from the original
        else:
            updates.append((None, r["id"]))
            last[key] = (r["id"], d)
    con.executemany("UPDATE claims SET first_claim_id=? WHERE id=?", updates)
    con.commit()


# ---------- realized ----------

def instruments(claim) -> list[tuple[str, str, str]]:
    """(instrument, kind, benchmark) for a claim: the theme ETF plus each named ticker."""
    t = themes()
    out = []
    if claim["theme"]:
        th = t[claim["theme"]]
        out.append((th["etf"], "etf", th["benchmark"]))
    for tk in json.loads(claim["tickers"]):
        if all(tk != o[0] for o in out):          # a named ticker can be the theme's own ETF
            out.append((tk, "ticker", BENCHMARK))
    return out


def measure(px: market.Prices, inst: str, bench: str, published: str, horizon: int,
            direction: str, today: dt.date) -> dict | None:
    if not px.has(inst) or (bench != "CASH" and not px.has(bench)):
        return None
    sign = 1 if direction == "long" else -1
    e_day = market.entry_date(published)
    e_date, e_px = px.first_open_on_or_after(inst, e_day)
    due = market.add_months(e_day, horizon)
    matured = due <= today
    x_date, x_px = (px.close_on_or_before(inst, min(due, today)) if e_date is not None else (None, None))
    if e_date is None or x_date is None or x_date <= e_date:
        # Not traded yet (e.g. an episode out on Friday, entry Monday): pre-call features only,
        # so the call can still be scored on the day. Outcome fields stay empty.
        return pre_call(px, inst, bench, published, sign, e_day)
    years = max((x_date - e_date).days / 365.25, 1 / 52)

    def ret(t):
        if t == "CASH":
            return 0.0
        _, a = px.first_open_on_or_after(t, e_date)
        _, b = px.close_on_or_before(t, x_date)
        return b / a - 1

    r, b = x_px / e_px - 1, ret(bench)
    excess = sign * (r - b) - (BORROW * years if sign < 0 else 0)

    pub = dt.date.fromisoformat(published)
    hist = px.closes(inst, pub - dt.timedelta(days=365), pub)
    if len(hist) < 60:
        return None
    back = px.closes(inst, pub - dt.timedelta(days=91), pub)
    trail = back.iloc[-1] / back.iloc[0] - 1
    if bench != "CASH":
        bb = px.closes(bench, pub - dt.timedelta(days=91), pub)
        trail -= bb.iloc[-1] / bb.iloc[0] - 1
    drawdown = hist.iloc[-1] / hist.max() - 1
    vol = float(np.log(hist).diff().std() * math.sqrt(252))
    z = excess / max(vol * math.sqrt(years), 0.05)
    contrarian = 1 + min(max(-sign * trail / CONTRARIAN_FULL, 0), 1)

    lead = None
    if matured and excess > 0:
        path = px.closes(inst, e_date, x_date) / e_px - 1
        if bench != "CASH":
            bp = px.closes(bench, e_date, x_date)
            path = path - (bp / bp.iloc[0] - 1).reindex(path.index).ffill()
        hit = path[sign * path >= excess / 2]
        if len(hit):
            lead = (hit.index[0] - e_date).days / 30.44
    return dict(entry_date=e_date.date().isoformat(), exit_date=x_date.date().isoformat(),
                ret=r, bench_ret=b, excess=excess, trailing_3m=trail, drawdown=drawdown,
                contrarian=contrarian, lead=lead, z=z, matured=int(matured), years=years)


def pre_call(px, inst, bench, published, sign, e_day) -> dict | None:
    pub = dt.date.fromisoformat(published)
    hist = px.closes(inst, pub - dt.timedelta(days=365), pub)
    if len(hist) < 60:
        return None
    back = px.closes(inst, pub - dt.timedelta(days=91), pub)
    trail = back.iloc[-1] / back.iloc[0] - 1
    if bench != "CASH":
        bb = px.closes(bench, pub - dt.timedelta(days=91), pub)
        trail -= bb.iloc[-1] / bb.iloc[0] - 1
    return dict(entry_date=e_day.isoformat(), exit_date=None, ret=None, bench_ret=None, excess=None,
                trailing_3m=trail, drawdown=hist.iloc[-1] / hist.max() - 1,
                contrarian=1 + min(max(-sign * trail / CONTRARIAN_FULL, 0), 1),
                lead=None, z=None, matured=0, years=None)


def realize(con, today: dt.date | None = None):
    today = today or dt.date.today()
    claims = con.execute("SELECT c.*, e.published FROM claims c JOIN episodes e ON e.id=c.episode_id"
                         " WHERE c.first_claim_id IS NULL AND e.published>=?", (ANALYSIS_START,)).fetchall()
    tickers = {BENCHMARK} | {i for c in claims for i, _, b in instruments(c)}
    market.refresh(con, tickers)
    px = market.Prices(con)
    con.execute("DELETE FROM scores")
    rows = []
    for c in claims:
        for inst, kind, bench in instruments(c):
            m = measure(px, inst, bench, c["published"], c["horizon_months"], c["direction"], today)
            if not m:
                continue
            score = None if m["z"] is None else (m["z"] * (m["contrarian"]) * CONVICTION_W[c["conviction"]]
                                                  * SPECIFICITY_W[c["specificity"]])
            rows.append((c["id"], inst, kind, m["entry_date"], m["exit_date"], m["ret"],
                         m["bench_ret"], m["excess"], m["trailing_3m"], m["drawdown"],
                         m["contrarian"], m["lead"], m["z"], score, m["matured"]))
    con.executemany("INSERT INTO scores VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    return len(rows)


# ---------- ex ante ----------

def primary(con):
    """One row per original claim: its ETF score if it has a theme, else its first ticker."""
    return con.execute("""
        SELECT c.*, e.published, s.instrument, s.kind, s.excess, s.z, s.score AS realized,
               s.contrarian, s.trailing_3m, s.matured, s.exit_date, s.entry_date, s.lead
        FROM claims c JOIN episodes e ON e.id=c.episode_id
        JOIN scores s ON s.claim_id=c.id
        WHERE c.first_claim_id IS NULL
          AND s.rowid = (SELECT s2.rowid FROM scores s2 WHERE s2.claim_id=c.id
                         ORDER BY s2.kind='etf' DESC, s2.rowid LIMIT 1)
        ORDER BY e.published, c.ts""").fetchall()


def ex_ante(rows, p: Params, explain: dict | None = None) -> dict[int, float]:
    """Walk forward in time; a call's track record only uses calls that matured before it."""
    out = {}
    done = sorted((r for r in rows if r["matured"]), key=lambda r: r["exit_date"])
    record = defaultdict(lambda: [0.0, 0])        # (speaker, category) -> [sum z, n]
    j = 0
    for r in rows:
        while j < len(done) and done[j]["exit_date"] < r["published"]:
            d = done[j]
            z = d["z"]
            rec = record[(speaker_group(d["speaker"]), category(d["theme"]))]
            rec[0] += z
            rec[1] += 1
            j += 1
        s, n = record[(speaker_group(r["speaker"]), category(r["theme"]))]
        track = s / (n + p.shrink) if n + p.shrink else 0.0
        mult = (r["contrarian"] if p.use_contrarian else 1.0) * CONVICTION_W[r["conviction"]] \
            * SPECIFICITY_W[r["specificity"]] * p.reaction[r["reaction"]] \
            * (p.stake if r["has_stake"] else 1.0)
        out[r["id"]] = (p.base + track) * mult
        if explain is not None:
            explain[r["id"]] = {
                "speaker_group": speaker_group(r["speaker"]), "category": category(r["theme"]),
                "record_n": n, "record_sum_z": round(s, 3), "shrink": p.shrink, "track": round(track, 4),
                "base": p.base,
                "contrarian": round(r["contrarian"], 3) if p.use_contrarian else 1.0,
                "contrarian_used": p.use_contrarian,
                "trailing_3m": r["trailing_3m"] if "trailing_3m" in r.keys() else None,
                "conviction": r["conviction"], "conviction_w": CONVICTION_W[r["conviction"]],
                "specificity": r["specificity"], "specificity_w": SPECIFICITY_W[r["specificity"]],
                "reaction": r["reaction"], "reaction_w": p.reaction[r["reaction"]],
                "has_stake": bool(r["has_stake"]), "stake_w": p.stake if r["has_stake"] else 1.0,
                "score": round(out[r["id"]], 4)}
    return out


# ---------- evaluation ----------

def evaluate(rows, scores: dict[int, float], start: str, end: str) -> dict:
    """Quintiles of ex_ante among matured calls made in [start, end]."""
    rs = [r for r in rows if r["matured"] and start <= r["published"] <= end and r["id"] in scores]
    if len(rs) < 10:
        return {"n": len(rs)}
    rs.sort(key=lambda r: scores[r["id"]])
    q = max(len(rs) // 5, 1)

    def stats(group):
        ann = [r["excess"] / (r["horizon_months"] / 12) for r in group]
        return {"n": len(group), "hit_rate": float(np.mean([r["excess"] > 0 for r in group])),
                "ann_excess": float(np.mean(ann))}
    top, bottom = stats(rs[-q:]), stats(rs[:q])
    return {"n": len(rs), "top": top, "bottom": bottom, "all": stats(rs),
            "passes": top["ann_excess"] > 0.05 and top["hit_rate"] > 0.55
            and top["ann_excess"] > bottom["ann_excess"]}


def tune(rows) -> tuple[Params, dict]:
    """Small grid on the training window only. Objective: top-quintile annualized excess."""
    best, best_v = Params(), None
    reactions = {
        "flat": {"agree": 1.0, "mixed": 1.0, "disagree": 1.0, "none": 1.0},
        "contrarian_host": {"agree": 0.8, "mixed": 1.0, "disagree": 1.2, "none": 1.0},
        "consensus": {"agree": 1.2, "mixed": 1.0, "disagree": 0.8, "none": 1.0},
    }
    for base in (0.1, 0.25, 0.5, 1.0):
        for shrink in (3.0, 5.0, 10.0):
            for rname, rw in reactions.items():
                for stake in (0.8, 1.0):
                    for uc in (True, False):
                        p = Params(base, shrink, rw, stake, uc)
                        ev = evaluate(rows, ex_ante(rows, p), ANALYSIS_START, TRAIN_END)
                        if "top" not in ev:
                            continue
                        v = ev["top"]["ann_excess"]
                        if best_v is None or v > best_v:
                            best, best_v = p, v
    return best, {"train_top_ann_excess": best_v}


def store_ex_ante(con, scores: dict[int, float], explain: dict | None = None):
    explain = explain or {}
    con.executemany("UPDATE claims SET ex_ante=?, ex_ante_why=? WHERE id=?",
                    [(v, json.dumps(explain.get(k)) if k in explain else None, k) for k, v in scores.items()])
    con.commit()


def track_records(rows, as_of: str, shrink: float) -> list[dict]:
    rec = defaultdict(lambda: [0.0, 0, 0])
    for r in rows:
        if r["matured"] and r["exit_date"] <= as_of:
            k = (speaker_group(r["speaker"]), category(r["theme"]))
            rec[k][0] += r["excess"] / (r["horizon_months"] / 12)
            rec[k][1] += 1
            rec[k][2] += r["excess"] > 0
    return sorted(({"speaker": k[0], "category": k[1], "n": n, "hit_rate": h / n,
                    "ann_excess": s / n, "shrunk": s / (n + shrink)}
                   for k, (s, n, h) in rec.items()), key=lambda d: -d["shrunk"])
