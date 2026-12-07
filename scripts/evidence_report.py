"""Evidence report: does All-In spot market moves early? One self-contained HTML file.

uv run python scripts/evidence_report.py  ->  data/reports/evidence-YYYY-MM-DD.html

Every assumption gets a chart, a table view, its n, and a verdict computed by a fixed rule
(bootstrap difference in mean excess return, matured calls only):
  supports      p < 0.10 in the assumed direction
  contradicts   p < 0.10 against it
  inconclusive  otherwise (or too few calls)
"""
import datetime as dt
import json
import math
import random
import statistics as st
from collections import defaultdict

import numpy as np

from allin_signals import attention as A
from allin_signals import db, market, score
from allin_signals.cli import load_params
from allin_signals.config import ANALYSIS_START, BENCHMARK, DATA, TRAIN_END, themes

HELD_OUT_START = "2025-01-01"
MIN_N = 15
rng = np.random.default_rng(7)


def ann(r):
    return r["excess"] / (r["horizon_months"] / 12)


def bootstrap_p(a, b, iters=5000):
    """One-sided p that mean(a) > mean(b) is chance; and the observed difference."""
    a, b = np.array(a), np.array(b)
    obs = a.mean() - b.mean()
    pool = np.concatenate([a, b])
    hits = 0
    for _ in range(iters):
        rng.shuffle(pool)
        if pool[:len(a)].mean() - pool[len(a):].mean() >= obs:
            hits += 1
    return obs, hits / iters


def verdict(a, b, label_a, label_b):
    if len(a) < MIN_N or len(b) < MIN_N:
        return {"verdict": "inconclusive", "why": f"too few matured calls ({label_a} n={len(a)}, {label_b} n={len(b)})"}
    diff, p = bootstrap_p(a, b)
    if p < 0.10:
        v = "supports"
    elif 1 - p < 0.10:
        v = "contradicts"
    else:
        v = "inconclusive"
    return {"verdict": v, "why": f"{label_a} {np.mean(a) * 100:+.1f}%/yr vs {label_b} {np.mean(b) * 100:+.1f}%/yr "
                                 f"(difference {diff * 100:+.1f} pts, p={min(p, 1 - p) if v != 'inconclusive' else p:.2f}, "
                                 f"n={len(a)} vs {len(b)})"}


def stats(group):
    if not group:
        return {"n": 0, "hit": None, "excess": None}
    return {"n": len(group), "hit": sum(r["excess"] > 0 for r in group) / len(group),
            "excess": st.mean(ann(r) for r in group)}


def main():
    con = db.connect()
    # calls from the latest episode have no outcome yet (entry at the next open): leave them out here
    rows = [dict(r) for r in score.primary(con) if r["published"] >= ANALYSIS_START and r["excess"] is not None]
    exa = score.ex_ante([r for r in score.primary(con)], load_params())
    for r in rows:
        r["ex_ante"] = exa.get(r["id"])
    matured = [r for r in rows if r["matured"]]
    out = {"generated": dt.date.today().isoformat(), "scope": ANALYSIS_START, "train_end": TRAIN_END,
           "held_out_start": HELD_OUT_START,
           "counts": {"episodes": con.execute("SELECT count(*) FROM episodes WHERE is_weekly=1 AND status='extracted'"
                                              " AND published>=?", (ANALYSIS_START,)).fetchone()[0],
                      "calls": len(rows), "matured": len(matured)}}

    # 1. Timelines: the six themes with the most calls
    px = market.Prices(con)
    by_theme = defaultdict(list)
    for r in rows:
        if r["kind"] == "etf":
            by_theme[r["theme"]].append(r)
    timelines = []
    for th, rs in sorted(by_theme.items(), key=lambda kv: -len(kv[1]))[:6]:
        cfg = themes()[th]
        etf, bench = cfg["etf"], cfg["benchmark"]
        s = px.closes(etf, ANALYSIS_START, dt.date.today())
        if bench != "CASH":
            b = px.closes(bench, ANALYSIS_START, dt.date.today()).reindex(s.index).ffill()
            rel = (s / s.iloc[0]) / (b / b.iloc[0]) * 100
        else:
            rel = s / s.iloc[0] * 100
        wk = rel.resample("W-FRI").last().dropna()
        pts = []
        for r in rs:
            d = rel[rel.index <= r["published"]]
            if not len(d):
                continue
            pts.append({"date": r["published"], "y": round(float(d.iloc[-1]), 2), "dir": r["direction"],
                        "speaker": r["speaker"], "claim": r["claim"], "excess": round(r["excess"] * 100, 1),
                        "matured": bool(r["matured"]), "conviction": r["conviction"]})
        timelines.append({"theme": th, "etf": etf, "bench": bench, "about": cfg["about"],
                          "line": [[d.strftime("%Y-%m-%d"), round(float(v), 2)] for d, v in wk.items()],
                          "calls": pts, "n_long": sum(p["dir"] == "long" for p in pts),
                          "n_short": sum(p["dir"] == "short" for p in pts)})
    out["timelines"] = timelines

    # 2. Gate B: ex-ante quintiles, train vs held-out
    def quintiles(lo, hi):
        rs = sorted([r for r in matured if lo <= r["published"] <= hi and r["ex_ante"] is not None],
                    key=lambda r: r["ex_ante"])
        if len(rs) < 10:
            return None
        q = [rs[int(i * len(rs) / 5): int((i + 1) * len(rs) / 5)] for i in range(5)]
        return [stats(g) for g in q]
    train_q, test_q = quintiles(ANALYSIS_START, TRAIN_END), quintiles(HELD_OUT_START, "2099")
    gate = {"train": train_q, "test": test_q, "bar": 0.05}
    if test_q:
        top, bottom = test_q[4], test_q[0]
        passed = top["excess"] > 0.05 and top["hit"] > 0.55 and top["excess"] > bottom["excess"]
        gate["verdict"] = "supports" if passed else "contradicts"
        gate["why"] = (f"Held-out top 20%: {top['excess'] * 100:+.1f}%/yr vs benchmark, {top['hit'] * 100:.0f}% hit "
                       f"(n={top['n']}); bottom 20%: {bottom['excess'] * 100:+.1f}%/yr. "
                       f"Pass bar: > +5%/yr, > 55% hit, top > bottom. {'PASS' if passed else 'FAIL'}.")
    else:
        gate["verdict"], gate["why"] = "inconclusive", "not enough matured held-out calls yet"
    strict = DATA / "gate.json"
    if strict.exists():
        g = json.loads(strict.read_text())
        if "market" in g:
            M, P, F = g["market"], g["placebo"], g["factor"]
            gate["verdict"] = "supports" if g["passes"] else "contradicts"
            gate["why"] = (f"Strict Gate B ({'PASS' if g['passes'] else 'FAIL'}, rules frozen {g['preregistration'][:12]}). "
                           f"Act tier n={g['n_act']} of {g['n_test']} held-out calls. "
                           f"Market bar: {M['mean_excess'] * 100:+.1f}%/yr, {M['hit'] * 100:.0f}% hit, p={M['p']:.3f} "
                           f"({'pass' if M['pass'] else 'fail'}). "
                           f"Placebo: beats {P['share_beaten'] * 100:.0f}% of random-direction portfolios "
                           f"(95th pct {P['p95'] * 100:+.1f}%/yr; {'pass' if P['pass'] else 'fail'}). "
                           f"After QQQ/SMH/MTUM exposure: {F['mean_alpha'] * 100:+.1f}%/yr, p={F['p']:.3f} "
                           f"({'pass' if F['pass'] else 'fail'}).")
            gate["strict"] = g
        elif "reason" in g:
            gate["verdict"], gate["why"] = "inconclusive", "Strict Gate B: " + g["reason"]
    out["gate"] = gate

    # 3-5. Groupings
    def grouped(key, order, labels):
        g = defaultdict(list)
        for r in matured:
            g[key(r)].append(r)
        return [{"label": labels.get(k, str(k)), **stats(g[k])} for k in order], g

    contr, cg = grouped(lambda r: "momentum" if r["contrarian"] <= 1.05 else ("mild" if r["contrarian"] <= 1.3 else "strong"),
                        ["momentum", "mild", "strong"],
                        {"momentum": "With the trend", "mild": "Mildly contrarian", "strong": "Strongly contrarian"})
    out["contrarian"] = {"bars": contr, **verdict([ann(r) for r in cg["mild"] + cg["strong"]],
                                                  [ann(r) for r in cg["momentum"]], "contrarian", "with-trend")}
    react, rg = grouped(lambda r: r["reaction"], ["agree", "mixed", "disagree", "none"],
                        {"agree": "Others agreed", "mixed": "Mixed", "disagree": "Others disagreed", "none": "No reaction"})
    out["reaction"] = {"bars": react, **verdict([ann(r) for r in rg["disagree"] + rg["mixed"]],
                                                [ann(r) for r in rg["agree"]], "dissent/mixed", "consensus")}
    conv, vg = grouped(lambda r: r["conviction"], [1, 2, 3], {1: "Hedged (1)", 2: "Clear (2)", 3: "Strong (3)"})
    out["conviction"] = {"bars": conv, **verdict([ann(r) for r in vg[3]], [ann(r) for r in vg[1] + vg[2]],
                                                 "conviction 3", "conviction 1-2")}
    out["all_calls"] = stats(matured)
    from allin_signals import gate as G
    if len(matured) >= MIN_N:
        ex = [ann(r) for r in matured]
        pb = G.month_bootstrap_p(ex, [r["published"][:7] for r in matured], np.random.default_rng(G.SEED))
        out["base"] = {"verdict": "supports" if pb < 0.10 else "inconclusive",
                       "why": f"all matured calls {np.mean(ex) * 100:+.1f}%/yr vs benchmark, "
                              f"{np.mean([r['excess'] > 0 for r in matured]) * 100:.0f}% hit (n={len(ex)}); "
                              f"month-clustered bootstrap p={pb:.3f} (calls in the same month move together)"}
    else:
        out["base"] = {"verdict": "inconclusive", "why": "too few"}

    # 6. Speaker x category
    cells = defaultdict(list)
    for r in matured:
        cells[(score.speaker_group(r["speaker"]), score.category(r["theme"]))].append(r)
    speakers = sorted({k[0] for k in cells}, key=lambda s: -sum(len(v) for k, v in cells.items() if k[0] == s))
    cats = sorted({k[1] for k in cells}, key=lambda c: -sum(len(v) for k, v in cells.items() if k[1] == c))
    out["grid"] = {"speakers": speakers, "categories": cats,
                   "cells": [{"speaker": s, "category": c, **stats(cells[(s, c)])} for s in speakers for c in cats]}
    sp = {s: [ann(r) for k, v in cells.items() if k[0] == s for r in v] for s in speakers}
    best = max(speakers, key=lambda s: np.mean(sp[s]) if len(sp[s]) >= MIN_N else -9)
    rest = [x for s in speakers if s != best for x in sp[s]]
    out["grid"].update(verdict(sp[best], rest, best, "everyone else"))
    out["grid"]["best"] = best

    # 7. Early attention vs placebo
    ts = A.topics(con)
    views = A._views(con)
    random.seed(1)
    groups = []
    for label, sel in (("All topics", lambda t: True), ("Market topics", lambda t: bool(t["themes"])),
                       ("Other topics", lambda t: not t["themes"])):
        real = [t for t in ts if t["novel"] and t["lead_ratio"] is not None and sel(t) and t["published"] >= ANALYSIS_START]
        plac = []
        for t in real:
            v = views[t["wiki"]]
            for _ in range(50):
                r = A.lead_ratio(v, (v.index[0] + (v.index[-1] - v.index[0]) * random.random()).date())
                if r:
                    plac.append(r)
        if not real or not plac:
            continue
        k, n, p0 = sum(t["lead_ratio"] >= 1.5 for t in real), len(real), sum(r >= 1.5 for r in plac) / len(plac)
        pv = sum(math.comb(n, i) * p0 ** i * (1 - p0) ** (n - i) for i in range(k, n + 1))
        groups.append({"label": label, "show": k / n, "placebo": p0, "n": n, "p": pv})
    allg = next((g for g in groups if g["label"] == "All topics"), None)
    early = sorted([t for t in ts if t["novel"] and (t["lead_ratio"] or 0) >= 1.5 and t["published"] >= ANALYSIS_START],
                   key=lambda t: -t["lead_ratio"])[:8]
    out["attention"] = {"groups": groups, "examples": [{"date": t["published"], "topic": t["topic"],
                                                        "ratio": round(t["lead_ratio"], 1)} for t in early],
                        "verdict": ("supports" if allg and allg["p"] < 0.10 else "inconclusive"),
                        "why": (f"New-on-the-show topics rose ≥1.5× in public attention {allg['show'] * 100:.0f}% of the time "
                                f"vs {allg['placebo'] * 100:.0f}% for the same Wikipedia articles at random dates "
                                f"(n={allg['n']}, p={allg['p']:.3f})") if allg else "no data"}

    # 8. Memorable calls vs the base rate: the 2026 SaaS story
    saas = [r for r in rows if r["theme"] == "software_saas" and r["published"] >= "2026-01-01"]
    out["saas"] = [{"date": r["published"], "speaker": r["speaker"], "dir": r["direction"], "claim": r["claim"],
                    "excess": round(r["excess"] * 100, 1), "matured": bool(r["matured"])} for r in saas]

    # 9. Stability by half-year
    halves = defaultdict(list)
    for r in matured:
        y, m = r["published"][:4], int(r["published"][5:7])
        halves[f"{y} H{1 if m <= 6 else 2}"].append(r)
    out["stability"] = [{"label": k, **stats(v)} for k, v in sorted(halves.items())]
    hs = [h for h in out["stability"] if h["n"] >= 10]
    same = hs and (all(h["excess"] > 0 for h in hs) or all(h["excess"] <= 0 for h in hs))
    out["stability_verdict"] = {"verdict": "supports" if same and hs[0]["excess"] > 0 else ("contradicts" if same else "inconclusive"),
                                "why": "; ".join(f"{h['label']}: {h['excess'] * 100:+.1f}%/yr, {h['hit'] * 100:.0f}% hit (n={h['n']})" for h in hs)}

    html = TEMPLATE.replace("/*DATA*/null", json.dumps(out, default=float).replace("</", "<\\/"))
    dest = DATA / "reports" / f"evidence-{dt.date.today().isoformat()}.html"
    dest.parent.mkdir(exist_ok=True)
    dest.write_text(html)
    print(dest)
    print(json.dumps({k: out[k].get("verdict") if isinstance(out[k], dict) else None
                      for k in ("gate", "contrarian", "reaction", "conviction", "grid", "attention", "base")}, indent=1))
    print("stability:", out["stability_verdict"])


TEMPLATE = open(__file__.replace("evidence_report.py", "evidence_template.html")).read()

if __name__ == "__main__":
    main()
