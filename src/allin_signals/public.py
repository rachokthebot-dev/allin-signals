"""Data for the general-audience pages: the two portfolios, what moved them, quotes, methodology numbers."""
import datetime as dt
import json

from . import dashboard, market, portfolio
from .config import BENCHMARK, ROOT

PLAIN = {  # instrument -> plain-language name for a general audience
    "SPY": "S&P 500", "QQQ": "Big Tech (Nasdaq 100)", "IGV": "Software stocks", "SMH": "Chip stocks",
    "CIBR": "Cybersecurity stocks", "ARKK": "Speculative growth stocks", "BOTZ": "Robotics stocks",
    "UFO": "Space stocks", "XLC": "Media & communications", "FINX": "Fintech stocks", "KBE": "Bank stocks",
    "KRE": "Regional banks", "BTC-USD": "Bitcoin", "ETH-USD": "Ethereum", "XLE": "Oil & gas stocks",
    "ICLN": "Clean energy stocks", "URA": "Uranium & nuclear", "XLU": "Utilities", "DBC": "Commodities",
    "GLD": "Gold", "TLT": "Long-term US Treasuries", "UUP": "US dollar", "FXI": "Chinese stocks",
    "EEM": "Emerging markets", "VGK": "European stocks", "IWM": "US small caps", "XHB": "Homebuilders",
    "VNQ": "Real estate (REITs)", "XBI": "Biotech stocks", "XLV": "Healthcare stocks", "ITA": "Defense stocks",
    "DRIV": "Electric vehicles & autos", "XRT": "Retail stocks", "XLI": "Industrials",
}


def plain(inst):
    return f"{PLAIN[inst]} ({inst})" if inst in PLAIN else inst


def book_view(con, px, book, today):
    nav = portfolio.nav(con, book, today)
    ps = con.execute("SELECT p.*, c.speaker, c.claim, c.quote, c.ts, c.ex_ante, e.published, e.title FROM positions p"
                     " JOIN claims c ON c.id=p.claim_id JOIN episodes e ON e.id=c.episode_id WHERE p.book=?"
                     " ORDER BY p.entry_date", (book,)).fetchall()
    def value_on(d):
        if nav.empty:
            return None
        s = nav["nav"][nav.index <= str(d)]
        return float(s.iloc[-1]) if len(s) else float(nav["nav"].iloc[0])
    positions, markers = [], []
    for p in ps:
        sign = 1 if p["side"] == "long" else -1
        bench = p["bench"] or BENCHMARK
        contrib = rel = None
        if p["entry_px"]:
            end = p["exit_date"] or today.isoformat()
            if p["exit_px"]:
                last = p["exit_px"]
            else:
                d, last = px.close_on_or_before(p["instrument"], end)
                last = float(last) if d is not None else None
            if last is not None:
                years = (dt.date.fromisoformat(end) - dt.date.fromisoformat(p["entry_date"])).days / 365.25
                borrow = 0.01 * years if sign < 0 else 0
                own = sign * (last / p["entry_px"] - 1) - borrow
                if bench == "CASH":
                    rel = own
                else:
                    _, b0 = px.first_open_on_or_after(bench, p["entry_date"])
                    _, b1 = px.close_on_or_before(bench, end)
                    rel = sign * ((last / p["entry_px"] - 1) - (b1 / b0 - 1)) - borrow
                contrib = p["weight"] * rel
        row = {"instrument": p["instrument"], "name": plain(p["instrument"]), "side": p["side"],
               "weight": p["weight"], "entry": p["entry_date"], "exit": p["exit_date"], "due": p["exit_due"],
               "reason": (p["exit_reason"] or "due").split(":")[0] if p["exit_date"] else None,
               "vs": "cash" if bench == "CASH" else "S&P 500", "result": rel, "contrib": contrib,
               "speaker": p["speaker"], "claim": p["claim"], "quote": p["quote"], "episode": p["title"],
               "published": p["published"], "pending": p["entry_px"] is None}
        positions.append(row)
        if p["entry_px"]:
            markers.append({"date": p["entry_date"], "y": value_on(p["entry_date"]), "kind": "open", **row})
        if p["exit_date"]:
            markers.append({"date": p["exit_date"], "y": value_on(p["exit_date"]), "kind": "close", **row})
    alloc = portfolio.allocation([p for p in ps if p["exit_date"] is None])
    for r in alloc["rows"]:
        r["name"] = "S&P 500 (SPY), the core" if r["kind"] == "core" else plain(r["holding"])
    last = nav.iloc[-1] if not nav.empty else None
    return {"label": dashboard.BOOK_LABELS[book], "start": portfolio.BOOK_STARTS[book],
            "nav": [] if nav.empty else [[d.strftime("%Y-%m-%d"), round(float(r.nav), 4), round(float(r.spy), 4)]
                                         for d, r in nav.iterrows()],
            "book": None if last is None else float(last.nav) - 1, "spy": None if last is None else float(last.spy) - 1,
            "positions": positions, "markers": markers, "allocation": alloc}


def quotes(con, since):
    out = []
    for r in con.execute("SELECT n.text, n.speaker, n.ts, n.category, e.published, e.title FROM notes n JOIN episodes e ON e.id=n.episode_id"
                         " WHERE n.kind='quote' AND e.is_weekly=1 AND e.published>=? ORDER BY e.published DESC, n.ts",
                         (since,)):
        out.append({"text": r["text"], "speaker": r["speaker"], "ts": r["ts"], "date": r["published"], "episode": r["title"],
                    "category": r["category"] or "Other"})
    return out


def model_comparison():
    """Eval numbers from ~/claude/lab/evals/local-extract (5 episodes; baseline = the production Claude model)."""
    lab = ROOT.parent.parent / "lab" / "evals" / "local-extract"
    names = {"claude-larger": "Claude, larger model", "gemma4-31b-qat-mtp": "Gemma 4 31B (local)",
             "qwen38-27b-mtplx-nothink-swap": "Qwen3.8 27B (local)", "gemma4-26b-a4b-qat-mtp": "Gemma 4 26B (local)",
             "inkling2-mini-mtplx-constrained": "Inkling 2 Mini (local)"}
    rows = []
    for tag, name in names.items():
        j = lab / f"judge_{tag}.json"
        outs = sorted((lab / "outputs" / tag).glob("*.json")) if (lab / "outputs" / tag).exists() else []
        if not j.exists() or not outs:
            continue
        judged = [x for x in json.loads(j.read_text()) if x.get("valid")]
        recs = [json.loads(f.read_text()) for f in outs]
        secs = [r["seconds"] for r in recs if r.get("seconds")]
        avg = lambda side, k: sum(x[side][k] for x in judged) / len(judged) if judged else None
        rows.append({"model": name, "valid": f"{len(judged)}/{len(recs)}",
                     "minutes": round(sum(secs) / len(secs) / 60, 1) if secs else None,
                     "complete": avg("local_scores", "calls_completeness"), "precise": avg("local_scores", "calls_precision"),
                     "takeaways": avg("local_scores", "takeaways_quality"),
                     "base_complete": avg("claude_scores", "calls_completeness"), "base_precise": avg("claude_scores", "calls_precision"),
                     "base_takeaways": avg("claude_scores", "takeaways_quality"),
                     "wins": sum(x["winner"] == "local" for x in judged), "ties": sum(x["winner"] == "tie" for x in judged),
                     "n": len(judged), "faithful": (sum(x["quote_faithful_local"] for x in judged) / len(judged)) if judged else None})
    return rows


def topics_data(con, since):
    """Monthly topic mix and keyword counts from quotes, takeaways and discussion topics."""
    import collections
    from .categorize import CATEGORIES, OTHER
    from .config import HOSTS
    rows = con.execute("SELECT n.kind, n.text, n.speaker, n.category, n.keywords, e.published, e.title FROM notes n"
                       " JOIN episodes e ON e.id=n.episode_id WHERE e.is_weekly=1 AND e.published>=?"
                       " AND n.kind IN ('quote','takeaway','attention') ORDER BY e.published", (since,)).fetchall()
    months = sorted({r["published"][:7] for r in rows})
    cats = CATEGORIES + [OTHER]
    mix = {m: {c: 0 for c in cats} for m in months}
    eps_per_month = collections.Counter(r[0][:7] for r in con.execute(
        "SELECT published FROM episodes WHERE is_weekly=1 AND status='extracted' AND published>=?", (since,)))
    # keyword normalisation: case-insensitive, merge plural with singular when both occur, drop hosts' names
    raw = collections.Counter(k.strip() for r in rows for k in json.loads(r["keywords"] or "[]"))
    lower = collections.defaultdict(collections.Counter)
    for k, n in raw.items():
        lower[k.lower()][k] += n
    def canon(k):
        k = k.lower()
        if k.endswith("s") and k[:-1] in lower:
            k = k[:-1]
        return k
    display = {}
    for k in lower:
        c = canon(k)
        display.setdefault(c, collections.Counter()).update(lower[k])
    hosts = {h.lower() for h in HOSTS} | {h.split()[-1].lower() for h in HOSTS}
    kw = collections.defaultdict(lambda: {"n": 0, "months": collections.Counter(), "cats": collections.Counter(), "items": []})
    for r in rows:
        cat = r["category"] or OTHER
        mix[r["published"][:7]][cat] += 1
        for k in {canon(x) for x in json.loads(r["keywords"] or "[]") if x.strip()}:
            if k in hosts:
                continue
            d = kw[k]
            d["n"] += 1
            d["months"][r["published"][:7]] += 1
            d["cats"][cat] += 1
            d["items"].append({"kind": r["kind"], "text": r["text"], "speaker": r["speaker"], "date": r["published"],
                               "episode": r["title"]})
    top = sorted(((k, d) for k, d in kw.items() if d["n"] >= 3), key=lambda x: -x[1]["n"])[:60]
    keywords = [{"k": display[k].most_common(1)[0][0], "n": d["n"], "cat": d["cats"].most_common(1)[0][0],
                 "months": [d["months"].get(m, 0) for m in months], "items": d["items"][-8:][::-1]} for k, d in top]
    return {"months": months, "categories": cats, "eps": [eps_per_month.get(m, 0) for m in months],
            "mix": [[mix[m][c] for c in cats] for m in months], "keywords": keywords, "n_items": len(rows)}
