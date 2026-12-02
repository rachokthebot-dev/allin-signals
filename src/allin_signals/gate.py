"""Strict Gate B, pre-registered (see `allin preregister`). Decides trades vs ideas-only.

1. No leakage: weights are tuned on calls up to TRAIN_END whose returns are marked at
   HELD_OUT_START, so nothing after the tuning window can influence the weights.
2. The Act tier = held-out matured calls scoring at or above the 80th percentile of training scores.
3. PASS needs all three, each judged against something other than our own numbers:
   a. Market bar: Act mean excess > +5%/yr vs each call's benchmark, hit rate > 55%, and a
      month-clustered bootstrap p < 0.05 that the mean excess is <= 0.
   b. Placebo: Act mean excess beats the 95th percentile of 1,000 portfolios holding the same
      instruments over the same windows with random directions.
   c. Skill, not exposure: mean excess after removing each instrument's pre-call beta to
      QQQ, SMH and MTUM is > 0 with month-clustered bootstrap p < 0.05.
"""
import datetime as dt
import json

import numpy as np

from . import market, score
from .config import ANALYSIS_START, TRAIN_END, themes

HELD_OUT_START = "2025-01-01"
FACTORS = ("QQQ", "SMH", "MTUM")
N_PLACEBO, N_BOOT, ALPHA, BAR_EXCESS, BAR_HIT = 1000, 5000, 0.05, 0.05, 0.55
SEED = 20261201

CRITERIA = {"held_out_start": HELD_OUT_START, "train_end": TRAIN_END, "analysis_start": ANALYSIS_START,
            "factors": FACTORS, "n_placebo": N_PLACEBO, "n_boot": N_BOOT, "alpha": ALPHA,
            "bar_excess": BAR_EXCESS, "bar_hit": BAR_HIT, "act_percentile": 80, "seed": SEED,
            "tuning": "returns marked at held_out_start, >= 0.25 years elapsed, 144-config grid, top-quintile objective"}


def train_rows(con, px):
    """Training calls re-measured with prices only up to HELD_OUT_START (no 2025 information)."""
    as_of = dt.date.fromisoformat(HELD_OUT_START)
    out = []
    for c in con.execute("SELECT c.*, e.published FROM claims c JOIN episodes e ON e.id=c.episode_id"
                         " WHERE c.first_claim_id IS NULL AND e.published BETWEEN ? AND ?",
                         (ANALYSIS_START, TRAIN_END)):
        insts = score.instruments(c)
        if not insts:
            continue
        inst, _, bench = insts[0]
        m = score.measure(px, inst, bench, c["published"], c["horizon_months"], c["direction"], as_of)
        if m:
            out.append({**dict(c), **m})
    return out


MIN_MARKED_YEARS = 0.25


def tune_marked(tr):
    """Grid-tune on training calls using returns marked at HELD_OUT_START (annualized over the time
    elapsed, >= 3 months), so no post-training prices are used. Track records inside the score
    still only count calls that had truly matured by each date."""
    usable = [r for r in tr if year_frac(r) >= MIN_MARKED_YEARS]
    best, best_v = score.Params(), None
    grid = [(b, k, rw, st, uc) for b in (0.1, 0.25, 0.5, 1.0) for k in (3.0, 5.0, 10.0)
            for rw in ({"agree": 1.0, "mixed": 1.0, "disagree": 1.0, "none": 1.0},
                       {"agree": 0.8, "mixed": 1.0, "disagree": 1.2, "none": 1.0},
                       {"agree": 1.2, "mixed": 1.0, "disagree": 0.8, "none": 1.0})
            for st in (0.8, 1.0) for uc in (True, False)]
    for b, k, rw, st, uc in grid:
        p = score.Params(b, k, rw, st, uc)
        sc = score.ex_ante(tr, p)
        rs = sorted((r for r in usable if r["id"] in sc), key=lambda r: sc[r["id"]])
        if len(rs) < 20:
            continue
        top = rs[-max(len(rs) // 5, 1):]
        v = float(np.mean([ann_excess(r) for r in top]))
        if best_v is None or v > best_v:
            best, best_v = p, v
    return best, {"n_usable": len(usable), "grid": len(grid), "train_top_marked_excess": best_v}


def with_returns(con, rows):
    """Attach the primary instrument's raw and benchmark returns (needed by the placebo)."""
    q = {(c, i): (ret, b) for c, i, ret, b in con.execute("SELECT claim_id, instrument, ret, bench_ret FROM scores")}
    for r in rows:
        r["ret"], r["bench_ret"] = q.get((r["id"], r["instrument"]), (None, None))
    return rows


def year_frac(r):
    return (dt.date.fromisoformat(r["exit_date"]) - dt.date.fromisoformat(r["entry_date"])).days / 365.25


def ann_excess(r):
    return r["excess"] / max(year_frac(r), 1 / 52)


def month_bootstrap_p(values, months, rng, n=N_BOOT):
    """One-sided p that the mean is <= 0, resampling whole months (calls in a month are correlated)."""
    by = {}
    for v, m in zip(values, months):
        by.setdefault(m, []).append(v)
    groups = list(by.values())
    if len(groups) < 3:
        return 1.0
    hits = 0
    for _ in range(n):
        pick = [groups[i] for i in rng.integers(0, len(groups), len(groups))]
        if np.mean([v for g in pick for v in g]) <= 0:
            hits += 1
    return hits / n


def placebo(rows, rng, n=N_PLACEBO):
    """Same instruments and windows, random directions. Returns the placebo means."""
    base = np.array([(r["ret"] - r["bench_ret"]) / max(year_frac(r), 1 / 52) for r in rows])
    borrow = np.array([score.BORROW for _ in rows])
    means = []
    for _ in range(n):
        s = rng.choice([-1, 1], len(rows))
        means.append(float(np.mean(s * base - np.where(s < 0, borrow, 0))))
    return np.array(means)


def factor_adjusted(px, r):
    """Excess after removing the instrument's pre-call beta to the factors, annualized, in the call's direction."""
    inst = r["instrument"]
    entry, exit_ = dt.date.fromisoformat(r["entry_date"]), dt.date.fromisoformat(r["exit_date"])
    pre = [px.closes(t, entry - dt.timedelta(days=370), entry - dt.timedelta(days=1)) for t in (inst,) + FACTORS]
    if any(len(p) < 150 for p in pre):
        return None
    import pandas as pd
    df = pd.concat([p.pct_change() for p in pre], axis=1, keys=range(len(pre))).dropna()
    y, X = df[0].values, np.column_stack([np.ones(len(df))] + [df[i].values for i in range(1, len(pre))])
    beta = np.linalg.lstsq(X, y, rcond=None)[0][1:]
    def window_ret(t):
        _, a = px.first_open_on_or_after(t, entry)
        _, b = px.close_on_or_before(t, exit_)
        return b / a - 1
    try:
        r_inst, r_f = window_ret(inst), np.array([window_ret(t) for t in FACTORS])
    except Exception:
        return None
    sign = 1 if r["direction"] == "long" else -1
    return sign * (r_inst - float(beta @ r_f)) / max(year_frac(r), 1 / 52)


def run(con, tune: bool = True) -> dict:
    rng = np.random.default_rng(SEED)
    market.refresh(con, set(FACTORS) | {"SPY"})
    px = market.Prices(con)
    tr = train_rows(con, px)
    params, tune_info = tune_marked(tr) if tune else (score.Params(), {})
    full = [dict(r) for r in score.primary(con)]
    scores = score.ex_ante(full, params)
    train_scores = [scores[r["id"]] for r in full if ANALYSIS_START <= r["published"] <= TRAIN_END and r["id"] in scores]
    cut = float(np.percentile(train_scores, 80)) if train_scores else float("inf")
    with_returns(con, full)
    test = [r for r in full if r["published"] >= HELD_OUT_START and r["matured"] and r["id"] in scores]
    act = [r for r in test if scores[r["id"]] >= cut]
    res = {"criteria": CRITERIA, "params": params.__dict__, "act_cut": cut, "tuning": tune_info,
           "n_train_marked": sum(r["matured"] for r in tr), "n_test": len(test), "n_act": len(act)}
    if len(act) < 10:
        res.update(passes=False, reason=f"only {len(act)} matured Act calls in the held-out window")
        return res
    ex = [ann_excess(r) for r in act]
    months = [r["published"][:7] for r in act]
    mkt_p = month_bootstrap_p(ex, months, rng)
    hit = float(np.mean([r["excess"] > 0 for r in act]))
    plac = placebo(act, rng)
    p95 = float(np.percentile(plac, 95))
    adj = [(factor_adjusted(px, r), r["published"][:7]) for r in act]
    adj = [(a, m) for a, m in adj if a is not None]
    adj_p = month_bootstrap_p([a for a, _ in adj], [m for _, m in adj], rng) if adj else 1.0
    everyone = [ann_excess(r) for r in test]
    res.update({
        "market": {"mean_excess": float(np.mean(ex)), "hit": hit, "p": mkt_p,
                   "pass": bool(np.mean(ex) > BAR_EXCESS and hit > BAR_HIT and mkt_p < ALPHA)},
        "placebo": {"real": float(np.mean(ex)), "p95": p95, "median": float(np.median(plac)),
                    "share_beaten": float(np.mean(plac < np.mean(ex))), "pass": bool(np.mean(ex) > p95)},
        "factor": {"mean_alpha": float(np.mean([a for a, _ in adj])) if adj else None, "n": len(adj), "p": adj_p,
                   "pass": bool(adj and np.mean([a for a, _ in adj]) > 0 and adj_p < ALPHA)},
        "all_test_calls_mean_excess": float(np.mean(everyone)) if everyone else None,
    })
    res["passes"] = res["market"]["pass"] and res["placebo"]["pass"] and res["factor"]["pass"]
    return res


FROZEN = ["src/allin_signals/gate.py", "src/allin_signals/score.py", "src/allin_signals/portfolio.py",
          "src/allin_signals/extract.py", "src/allin_signals/market.py", "config/themes.yaml"]


def fingerprint(root) -> dict:
    import hashlib
    files = {f: hashlib.sha256((root / f).read_bytes()).hexdigest() for f in FROZEN}
    blob = json.dumps({"files": files, "criteria": CRITERIA}, sort_keys=True, default=list).encode()
    return {"files": files, "criteria": CRITERIA, "sha256": hashlib.sha256(blob).hexdigest()}
