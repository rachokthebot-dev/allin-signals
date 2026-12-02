"""Transcript -> claims, takeaways, quotes and attention topics, via Claude.

Claude only extracts what was said. It never sees the episode date or title and never judges
whether a call worked; prices do that in score.py. This keeps hindsight out of the data.
"""
import json

from . import llm
from .config import DATA, EXCLUDED_TICKERS, HOSTS, themes

EXTRACTIONS = DATA / "extractions"

PROMPT = """You are extracting market calls from a podcast transcript for a backtest.

The speakers are labelled SPEAKER_00, SPEAKER_01, ... The regular hosts are {hosts}.
Guests appear sometimes. Work out who each label is from how people address each other
and introduce themselves. Use "Unknown" if you cannot tell.

RULES
- Extract only what is said in this transcript. Do not use outside knowledge of what
  happened later, and do not judge whether a call was right.
- A CLAIM is a testable view on where an asset, sector or theme is heading: a buy/sell/avoid,
  "X will outperform/collapse", "this selloff is overdone", "rates will fall", etc.
  Skip vague statements ("AI is a big deal"), pure politics with no market view, and
  descriptions of what already happened.
- signal_type: "explicit" (a direct position or buy/sell view), "thesis" (a reasoned
  directional view on a sector/theme), "overreaction" (the market has over- or under-
  reacted and will reverse).
- theme: a key from THEMES below ONLY if that theme's instrument is a direct expression of
  the view (a view on enterprise software -> software_saas). If the view is about one company,
  a private company, a token or a niche that the theme only loosely covers (a single altcoin,
  one hardware maker, a narrow sub-industry), use null and rely on tickers. If there is neither
  a fitting theme nor a listed US ticker, do not extract the claim.
- tickers: only tickers or companies actually named for this claim, as US tickers
  (e.g. "NVDA", "CRM"). Private companies: leave out. Empty list if none.
- direction: "long" (will go up / outperform) or "short" (will go down / underperform).
- horizon_months: the horizon if stated; otherwise 12.
- conviction: 1 = hedged ("might", "could"), 2 = clear view, 3 = strong ("I'm buying",
  "I'd bet heavily", "100%").
- specificity: "ticker", "sector" or "theme".
- has_stake: true if the speaker says they or their fund own, invested in or advise it.
- reaction: how the other speakers responded: "agree", "mixed", "disagree" or "none".
- ts: seconds from the [mm:ss] or [h:mm:ss] marker where the claim starts.
- quote: the speaker's words, verbatim, at most 60 words.

Also extract:
- takeaways: the 3-5 most insightful ideas in the episode, tradeable or not. Prefer mental
  models, frameworks, sharp reads on how an industry works, and surprising facts. Skip news
  recaps. One or two sentences each, in your words.
- quotes: the 2-3 most memorable lines, verbatim, at most 40 words each.
- attention: market-relevant topics discussed at length (a few minutes or more). For each:
  a short noun phrase, a theme key or null, and the English Wikipedia article title that
  best matches the topic (e.g. "Stablecoin", "Humanoid robot", "Software as a service"),
  or null if there is no good article.

THEMES (key: description)
{themes}

TRANSCRIPT
{transcript}
"""

_SPEAKER = {"type": "string"}
_TS = {"type": "number"}
SCHEMA = {
    "type": "object",
    "required": ["speakers", "claims", "takeaways", "quotes", "attention"],
    "properties": {
        "speakers": {"type": "array", "items": {
            "type": "object", "required": ["label", "name"],
            "properties": {"label": {"type": "string"}, "name": {"type": "string"}}}},
        "claims": {"type": "array", "items": {
            "type": "object",
            "required": ["speaker", "ts", "quote", "claim", "signal_type", "theme", "tickers",
                         "direction", "horizon_months", "conviction", "specificity",
                         "has_stake", "reaction"],
            "properties": {
                "speaker": _SPEAKER, "ts": _TS,
                "quote": {"type": "string"}, "claim": {"type": "string"},
                "signal_type": {"enum": ["explicit", "thesis", "overreaction"]},
                "theme": {"type": ["string", "null"]},
                "tickers": {"type": "array", "items": {"type": "string"}},
                "direction": {"enum": ["long", "short"]},
                "horizon_months": {"type": "integer", "minimum": 1, "maximum": 60},
                "conviction": {"type": "integer", "minimum": 1, "maximum": 3},
                "specificity": {"enum": ["ticker", "sector", "theme"]},
                "has_stake": {"type": "boolean"},
                "reaction": {"enum": ["agree", "mixed", "disagree", "none"]}}}},
        "takeaways": {"type": "array", "items": {
            "type": "object", "required": ["speaker", "ts", "text", "theme"],
            "properties": {"speaker": _SPEAKER, "ts": _TS, "text": {"type": "string"},
                           "theme": {"type": ["string", "null"]}}}},
        "quotes": {"type": "array", "items": {
            "type": "object", "required": ["speaker", "ts", "text"],
            "properties": {"speaker": _SPEAKER, "ts": _TS, "text": {"type": "string"}}}},
        "attention": {"type": "array", "items": {
            "type": "object", "required": ["topic", "theme", "wiki"],
            "properties": {"topic": {"type": "string"}, "theme": {"type": ["string", "null"]},
                           "wiki": {"type": ["string", "null"]}}}},
    },
}


def _clock(t: float) -> str:
    t = int(t)
    h, m, s = t // 3600, t % 3600 // 60, t % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def render(segments) -> str:
    return "\n".join(f"[{_clock(s['start'])}] {s['speaker']}: {s['text']}" for s in segments)


def prompt_for(segments) -> str:
    th = "\n".join(f"{k}: {v['about']}" for k, v in themes().items())
    return PROMPT.format(hosts=", ".join(HOSTS), themes=th, transcript=render(segments))


def clean(out: dict) -> dict:
    """Drop unknown themes, the excluded tickers, and name speakers."""
    names = {s["label"]: s["name"] for s in out["speakers"]}
    valid = set(themes())
    for c in out["claims"]:
        c["speaker"] = names.get(c["speaker"], c["speaker"])
        c["tickers"] = sorted({t.upper().strip() for t in c["tickers"]} - EXCLUDED_TICKERS)
        if c["theme"] not in valid:
            c["theme"] = None
    out["claims"] = [c for c in out["claims"] if c["theme"] or c["tickers"]]
    for k in ("takeaways", "quotes"):
        for t in out[k]:
            t["speaker"] = names.get(t["speaker"], t["speaker"])
    for t in out["takeaways"] + out["attention"]:
        if t.get("theme") not in valid:
            t["theme"] = None
    return out


def store(con, ep_id: str, out: dict):
    ids = "SELECT id FROM claims WHERE episode_id=?"
    if con.execute(f"SELECT 1 FROM positions WHERE book='live' AND claim_id IN ({ids})", (ep_id,)).fetchone():
        raise RuntimeError("episode has live paper trades; refusing to re-extract")
    con.execute(f"DELETE FROM positions WHERE book='backtest' AND claim_id IN ({ids})", (ep_id,))
    con.execute(f"DELETE FROM scores WHERE claim_id IN ({ids})", (ep_id,))
    con.execute("UPDATE claims SET first_claim_id=NULL WHERE first_claim_id IN "
                f"({ids})", (ep_id,))          # dedupe reruns in score.py
    con.execute("DELETE FROM claims WHERE episode_id=?", (ep_id,))
    con.execute("DELETE FROM notes WHERE episode_id=?", (ep_id,))
    con.execute("DELETE FROM speaker_names WHERE episode_id=?", (ep_id,))
    con.executemany("INSERT INTO speaker_names VALUES (?,?,?)",
                    [(ep_id, s["label"], s["name"]) for s in out["speakers"]])
    con.executemany(
        "INSERT INTO claims (episode_id,speaker,ts,quote,claim,signal_type,theme,tickers,direction,"
        "horizon_months,conviction,specificity,has_stake,reaction) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(ep_id, c["speaker"], c["ts"], c["quote"], c["claim"], c["signal_type"], c["theme"],
          json.dumps(c["tickers"]), c["direction"], c["horizon_months"], c["conviction"],
          c["specificity"], int(c["has_stake"]), c["reaction"]) for c in out["claims"]])
    notes = ([("takeaway", t["speaker"], t["ts"], t["text"], [t["theme"]] if t["theme"] else [], None)
              for t in out["takeaways"]] +
             [("quote", t["speaker"], t["ts"], t["text"], [], None) for t in out["quotes"]] +
             [("attention", None, None, t["topic"], [t["theme"]] if t["theme"] else [], t["wiki"])
              for t in out["attention"]])
    con.executemany("INSERT INTO notes (episode_id,kind,speaker,ts,text,themes,wiki)"
                    " VALUES (?,?,?,?,?,?,?)",
                    [(ep_id, k, s, ts, txt, json.dumps(th), w) for k, s, ts, txt, th, w in notes])
    con.execute("UPDATE episodes SET status='extracted' WHERE id=?", (ep_id,))
    con.commit()


def run(con, ep) -> int:
    segs = con.execute("SELECT start,speaker,text FROM segments WHERE episode_id=? ORDER BY start",
                       (ep["id"],)).fetchall()
    raw = llm.ask(prompt_for(segs), SCHEMA)
    EXTRACTIONS.mkdir(parents=True, exist_ok=True)      # keep Claude's raw output
    (EXTRACTIONS / f"{ep['published']}_{ep['id'][-8:]}.json").write_text(json.dumps(raw, indent=1))
    out = clean(raw)
    store(con, ep["id"], out)
    return len(out["claims"])
