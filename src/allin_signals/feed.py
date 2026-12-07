import datetime as dt
import re
import time

import feedparser

from . import llm
from .config import FEED_URL


def _minutes(d: str) -> float:
    parts = [int(x) for x in str(d).split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    h, m, s = parts
    return h * 60 + m + s / 60


def rule(title: str, minutes: float) -> bool | None:
    """Cheap certain cases. None = ask Claude."""
    if title.startswith("#") or " | " in title or "All-In Summit" in title:
        return False                      # Summit, Live, DC and Interview specials
    if minutes < 60:
        return False                      # weekly shows run 70-130 min
    if re.match(r"E\d+\b", title) and "conversation with" not in title:
        return True
    return None


def fallback_weekly(r) -> bool:
    """When Claude can't classify: weekly shows run 70+ min, drop Thu-Sun, and aren't interviews."""
    t = r["title"]
    day = dt.date.fromisoformat(r["published"]).weekday()
    interview = bool(re.match(r"^[A-Z][\w.'&-]*(?: [A-Z&][\w.'&-]*){0,3}(?::| on )", t)) or "conversation with" in t
    return r["duration_min"] >= 70 and day in (3, 4, 5, 6) and not interview


CLASSIFY_PROMPT = """You classify episodes of the All-In podcast.

WEEKLY = the regular weekly news roundtable where the hosts (Chamath, Jason, Sacks, Friedberg)
discuss several news topics. A weekly show can have a guest co-host ("with bestie Gavin Baker")
and still be WEEKLY.
OTHER = a one-on-one or panel interview ("In conversation with X", "X on Y", "Name: topic"),
a live event, a pitch competition, or any other special.

Titles that list several unrelated news topics separated by commas are almost always WEEKLY.

Episodes (id<TAB>date<TAB>minutes<TAB>title):
{rows}

Return every id with weekly=true or false."""

SCHEMA = {
    "type": "object",
    "properties": {"episodes": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "string"}, "weekly": {"type": "boolean"}},
        "required": ["id", "weekly"]}}},
    "required": ["episodes"],
}


def classify(con) -> int:
    rows = con.execute("SELECT id,title,published,duration_min FROM episodes"
                       " WHERE is_weekly IS NULL").fetchall()
    if not rows:
        return 0
    idx = {str(i): r["id"] for i, r in enumerate(rows)}
    listing = "\n".join(f"{i}\t{r['published']}\t{r['duration_min']:.0f}\t{r['title']}"
                        for i, r in enumerate(rows))
    try:
        out = llm.ask(CLASSIFY_PROMPT.format(rows=listing), SCHEMA)
    except llm.LLMError as err:                  # e.g. usage limit: fall back to rules, never block an alert
        print(f"classify: Claude unavailable ({str(err)[:80]}); using rules")
        out = {"episodes": [{"id": i, "weekly": fallback_weekly(r)} for i, r in zip(idx, rows)]}
    for e in out["episodes"]:
        if e["id"] in idx:
            con.execute("UPDATE episodes SET is_weekly=? WHERE id=?", (int(e["weekly"]), idx[e["id"]]))
    con.commit()
    return len(out["episodes"])


def fetch() -> list[dict]:
    f = feedparser.parse(FEED_URL)
    out = []
    for e in f.entries:
        audio = next((l.href for l in e.get("links", []) if l.get("rel") == "enclosure"), None)
        mins = _minutes(e.get("itunes_duration", "0"))
        weekly = rule(e.title.strip(), mins)
        out.append({
            "id": e.get("id") or e.link,
            "title": e.title.strip(),
            "published": time.strftime("%Y-%m-%d", e.published_parsed),
            "duration_min": round(mins, 1),
            "audio_url": audio,
            "is_weekly": None if weekly is None else int(weekly),
        })
    return out


def sync(con) -> int:
    """Insert new episodes, then classify any that the rules could not decide."""
    before = con.total_changes
    con.executemany(
        "INSERT OR IGNORE INTO episodes (id,title,published,duration_min,audio_url,is_weekly)"
        " VALUES (:id,:title,:published,:duration_min,:audio_url,:is_weekly)", fetch())
    con.commit()
    added = con.total_changes - before
    classify(con)
    return added
