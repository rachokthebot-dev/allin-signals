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


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("cmd", choices=["run", "score"])
    a.add_argument("--url", default="http://127.0.0.1:8082")
    args = a.parse_args()
    run(args.url) if args.cmd == "run" else score_audit()
