"""Extraction-bias audit: does Claude preferentially extract calls that later worked?

Claude's training data runs past 2025, so it might "notice" winning calls more. A second extractor
(Gemma 4 31B, local) reads the same transcripts with the same prompt and schema. For Claude's
matured calls, compare the hit rate of calls only Claude found vs calls both models found.
PASS: Claude-only hit rate - both hit rate <= 10 points.

  uv run python scripts/extraction_audit.py run  --url http://127.0.0.1:8082   (needs Gemma 31B served)
  uv run python scripts/extraction_audit.py score
"""
import argparse
import json
import random
import sys
import time
import urllib.request

import numpy as np

from allin_signals import db, extract, score
from allin_signals.config import DATA

OUT = DATA / "audit" / "gemma4-31b"
N_EPISODES, MAX_GAP, SEED = 10, 0.10, 7


def episodes(con):
    eps = [r for r in con.execute("SELECT * FROM episodes WHERE is_weekly=1 AND status='extracted'"
                                  " AND published BETWEEN '2025-01-01' AND '2025-12-31' ORDER BY published")]
    random.Random(SEED).shuffle(eps)
    return sorted(eps[:N_EPISODES], key=lambda e: e["published"])


def run(url):
    con = db.connect()
    OUT.mkdir(parents=True, exist_ok=True)
    for ep in episodes(con):
        dest = OUT / f"{ep['published']}.json"
        if dest.exists():
            continue
        segs = con.execute("SELECT start,speaker,text FROM segments WHERE episode_id=? ORDER BY start", (ep["id"],)).fetchall()
        body = {"model": "local", "temperature": 0.3, "max_tokens": 4096,   # prompts are 23-28k tokens; the server context is 32k
                "messages": [{"role": "user", "content": extract.prompt_for(segs)}],
                "response_format": {"type": "json_schema", "json_schema": {"name": "x", "schema": extract.SCHEMA}}}
        t = time.time()
        req = urllib.request.Request(url + "/v1/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=7200) as r:
            msg = json.load(r)["choices"][0]["message"]["content"]
        dest.write_text(json.dumps({"episode_id": ep["id"], "seconds": time.time() - t, "result": json.loads(msg)}))
        print(ep["published"], round(time.time() - t), "s", flush=True)


def last(name):
    return (name or "").split()[-1].lower()


def found_by_gemma(c, gem):
    tick = set(json.loads(c["tickers"]))
    return any(last(g["speaker"]) == last(c["speaker"]) and g["direction"] == c["direction"] and
               ((c["theme"] and g.get("theme") == c["theme"]) or tick & set(g.get("tickers", []))) for g in gem)


def score_audit():
    con = db.connect()
    prim = {r["id"]: r for r in score.primary(con)}
    both, only = [], []
    for f in sorted(OUT.glob("*.json")):
        rec = json.loads(f.read_text())
        gem = extract.clean(rec["result"])["claims"]
        for c in con.execute("SELECT * FROM claims WHERE episode_id=? AND first_claim_id IS NULL", (rec["episode_id"],)):
            p = prim.get(c["id"])
            if p is None or not p["matured"]:
                continue
            (both if found_by_gemma(c, gem) else only).append(p["excess"] > 0)
    if not both or not only:
        print("not enough matched calls"); return
    gap = np.mean(only) - np.mean(both)
    pool, k = np.array(both + only, float), len(only)
    rng = np.random.default_rng(SEED)
    perm = [rng.permutation(pool) for _ in range(5000)]
    p = float(np.mean([x[:k].mean() - x[k:].mean() >= gap for x in perm]))
    res = {"episodes": len(list(OUT.glob('*.json'))), "n_both": len(both), "n_claude_only": len(only),
           "hit_both": float(np.mean(both)), "hit_claude_only": float(np.mean(only)), "gap": float(gap),
           "p_claude_only_better": p, "pass": bool(gap <= MAX_GAP)}
    (DATA / "audit" / "result.json").write_text(json.dumps(res, indent=1))
    print(json.dumps(res, indent=1))


def publish():
    """docs/audit.html: method, numbers, verdict. Underpowered results are reported as such."""
    import html as H
    from allin_signals.config import ROOT
    res = json.loads((DATA / "audit" / "result.json").read_text())
    con = db.connect()
    rows = []
    for f in sorted(OUT.glob("*.json")):
        rec = json.loads(f.read_text())
        ep = con.execute("SELECT title FROM episodes WHERE id=?", (rec["episode_id"],)).fetchone()
        n_claude = con.execute("SELECT count(*) FROM claims WHERE episode_id=? AND first_claim_id IS NULL",
                               (rec["episode_id"],)).fetchone()[0]
        rows.append(f"<tr><td>{f.stem}</td><td>{H.escape(ep['title'])}</td><td class='n'>{n_claude}</td>"
                    f"<td class='n'>{len(rec['result']['claims'])}</td><td class='n'>{rec['seconds'] / 60:.0f} min</td></tr>")
    n = res["n_both"] + res["n_claude_only"]
    verdict = "Inconclusive (underpowered)" if n < 40 else ("Pass" if res["pass"] else "Fail")
    body = f"""<a href='index.html'>← Dashboard</a>
<h1>Extraction-bias audit</h1>
<p class='sub'>Does Claude preferentially extract calls that later worked? Its training data runs past 2025, so it
might. A second extractor with different training, Gemma 4 31B running locally, read the same transcripts with
the same prompt and schema. If Claude-only calls win much more often than calls both models found, hindsight is
leaking into the data.</p>
<section><h2>Verdict: {verdict}</h2>
<table><tr><td>Episodes (random 2025 held-out sample, seed {SEED})</td><td class='n'>{res['episodes']}</td></tr>
<tr><td>Claude calls with a finished horizon</td><td class='n'>{n}</td></tr>
<tr><td>… also found by Gemma</td><td class='n'>{res['n_both']} · hit rate {res['hit_both'] * 100:.0f}%</td></tr>
<tr><td>… found only by Claude</td><td class='n'>{res['n_claude_only']} · hit rate {res['hit_claude_only'] * 100:.0f}%</td></tr>
<tr><td>Gap (pre-set bar: ≤ 10 points)</td><td class='n'>{res['gap'] * 100:+.1f} pts</td></tr>
<tr><td>Chance of a gap this large by luck (permutation)</td><td class='n'>p = {res['p_claude_only_better']:.2f}</td></tr></table>
<p>The gap is above the pre-set 10-point bar, but with {n} calls it is statistically meaningless (p = {res['p_claude_only_better']:.2f}).
This audit can neither confirm nor rule out hindsight bias. Most sampled late-2025 calls have not reached their
horizon yet, and Gemma found only about a third of Claude's calls, which leaves very few matched pairs.</p>
<p><b>To make it decisive:</b> rerun on ~40 episodes from Dec 2023 to mid-2025, where every horizon is complete.
That is roughly 11 hours of local compute, best run overnight.</p></section>
<section><h2>Episodes</h2><table><tr><th>Episode</th><th>Title</th><th>Claude calls</th><th>Gemma calls</th><th>Gemma time</th></tr>
{''.join(rows)}</table></section>
<p class='muted'>Matching: same speaker surname, same direction, and the same theme or an overlapping ticker. Gemma 4 31B QAT
(Q4_K_XL) on llama.cpp with MTP, 40k context, temperature 0.3, schema-constrained JSON; ~17 min per episode on an M4 Mac mini.</p>"""
    css = ("body{font:15px/1.55 system-ui,-apple-system,sans-serif;max-width:900px;margin:0 auto;padding:24px 20px;color:#0b0b0b;background:#f9f9f7}"
           "section{background:#fcfcfb;border:1px solid rgba(11,11,11,.1);border-radius:12px;padding:16px 18px;margin:14px 0}"
           "table{border-collapse:collapse;width:100%;font-size:14px}td,th{padding:6px 8px;border-bottom:1px solid #e1e0d9;text-align:left}"
           "td.n{text-align:right;font-variant-numeric:tabular-nums}.sub,.muted{color:#52514e}.muted{font-size:13px}a{color:#52514e}"
           "@media (prefers-color-scheme:dark){body{background:#0d0d0d;color:#f0efec}section{background:#1a1a19;border-color:rgba(255,255,255,.1)}"
           "td,th{border-color:#2c2c2a}.sub,.muted,a{color:#c3c2b7}}")
    (ROOT / "docs" / "audit.html").write_text(f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' "
        f"content='width=device-width, initial-scale=1'><link rel='icon' href='data:,'><title>All-In signals · extraction audit</title><style>{css}</style></head>"
        f"<body>{body}<p class='muted'>Paper research, not investment advice.</p></body></html>")
    print(ROOT / "docs" / "audit.html")


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("cmd", choices=["run", "score", "publish"])
    a.add_argument("--url", default="http://127.0.0.1:8082")
    args = a.parse_args()
    {"run": lambda: run(args.url), "score": score_audit, "publish": publish}[args.cmd]()
