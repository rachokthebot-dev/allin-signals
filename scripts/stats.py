"""Assumption checks over scored calls. Usage: uv run python scripts/stats.py [pilot]"""
import random
import statistics as st
import sys
from collections import defaultdict

from allin_signals import attention as A
from allin_signals import db, score
from allin_signals.cli import pilot_ids

con = db.connect()
rows = score.primary(con)
if "pilot" in sys.argv:
    ids = set(pilot_ids())
    rows = [r for r in rows if r["episode_id"] in ids]


def summ(g):
    if not g:
        return "n=0"
    ex = [r["excess"] for r in g]
    return (f"n={len(g):3d} hit={sum(e > 0 for e in ex) / len(g) * 100:4.0f}% "
            f"mean={st.mean(ex) * 100:+6.1f}% median={st.median(ex) * 100:+6.1f}%")


def table(name, key, data):
    g = defaultdict(list)
    for r in data:
        g[key(r)].append(r)
    for v, l in sorted(g.items(), key=lambda x: -len(x[1])):
        print(f"  {name:11} {str(v):22} {summ(l)}")


for label, data in (("ALL", rows), ("MATURED", [r for r in rows if r["matured"]]),
                    ("2020-2025", [r for r in rows if r["published"] < "2026"]),
                    ("2026", [r for r in rows if r["published"] >= "2026"])):
    print(f"\n== {label}: {summ(data)}")
    table("speaker", lambda r: score.speaker_group(r["speaker"]), data)
    table("direction", lambda r: r["direction"], data)
    table("contrarian", lambda r: "contrarian" if r["contrarian"] > 1.15 else "momentum", data)
    table("reaction", lambda r: r["reaction"], data)
    table("conviction", lambda r: r["conviction"], data)
    table("signal", lambda r: r["signal_type"], data)

pairs = defaultdict(dict)
for cid, kind, ex in con.execute("SELECT s.claim_id, s.kind, s.excess FROM scores s"):
    pairs[cid].setdefault(kind, []).append(ex)
ids = {r["id"] for r in rows}
both = [(st.mean(v["ticker"]), v["etf"][0]) for k, v in pairs.items() if k in ids and "ticker" in v and "etf" in v]
if both:
    print(f"\nnamed tickers vs theme ETF (same calls): n={len(both)} ticker {st.mean(t for t, _ in both) * 100:+.1f}%"
          f" etf {st.mean(e for _, e in both) * 100:+.1f}%")

ts = A.topics(con)
views = A._views(con)
real = [t for t in ts if t["novel"] and t["lead_ratio"] is not None]
random.seed(1)
plac = []
for t in real:
    v = views[t["wiki"]]
    for _ in range(50):
        r = A.lead_ratio(v, (v.index[0] + (v.index[-1] - v.index[0]) * random.random()).date())
        if r:
            plac.append(r)
share = lambda x: sum(r >= 1.5 for r in x) / len(x) * 100
print(f"\nattention: topics {len(ts)}, with views {sum(t['wiki'] in views for t in ts)}, novel+window {len(real)}")
if real:
    print(f"  show topics >=1.5x: {share([t['lead_ratio'] for t in real]):.0f}%  median {st.median(t['lead_ratio'] for t in real):.2f}")
    print(f"  placebo     >=1.5x: {share(plac):.0f}%  median {st.median(plac):.2f}  (n={len(plac)})")
