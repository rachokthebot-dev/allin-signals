"""Tag episode notes (quotes, takeaways, discussion topics) with a plain-language category and 1-3 keywords.
Claude, in batches; never blocks the site (untagged notes show as "Other" and retry on the next build)."""
import json

from . import llm

CATEGORIES = ["AI & technology", "Markets & investing", "Economy & policy", "Politics & government",
              "Business & leadership", "World & geopolitics", "Science, health & society"]
OTHER = "Other"

PROMPT = """You tag items from a weekly business and tech podcast.
For each item give:
- category: the one a general reader would look under:
{cats}
- keywords: 1 to 3 short keywords naming what it is about: companies, people, products or topics
  (e.g. "Nvidia", "Anthropic", "tariffs", "AI agents", "interest rates", "China"). Use the common
  canonical spelling, Title Case for names, lower case for generic topics. No generic words like
  "AI" alone, "market", "economy", "company".

Items (id<TAB>kind<TAB>text):
{rows}
"""
SCHEMA = {"type": "object", "required": ["items"], "properties": {"items": {"type": "array", "items": {
    "type": "object", "required": ["id", "category", "keywords"],
    "properties": {"id": {"type": "string"}, "category": {"enum": CATEGORIES},
                   "keywords": {"type": "array", "items": {"type": "string"}, "maxItems": 3}}}}}}


def categorize(con, since: str, batch: int = 70) -> int:
    rows = con.execute("SELECT n.id, n.kind, n.text FROM notes n JOIN episodes e ON e.id=n.episode_id"
                       " WHERE e.is_weekly=1 AND n.keywords IS NULL AND e.published>=?"
                       " AND n.kind IN ('quote','takeaway','attention')", (since,)).fetchall()
    done = 0
    for i in range(0, len(rows), batch):
        chunk = rows[i:i + batch]
        listing = "\n".join(f"{r['id']}\t{r['kind']}\t{' '.join(r['text'].split())}" for r in chunk)
        try:
            out = llm.ask(PROMPT.format(cats="\n".join(f"  - {c}" for c in CATEGORIES), rows=listing), SCHEMA)
        except llm.LLMError as err:                       # usage limit etc.: retry on the next build
            print(f"categorize: Claude unavailable ({str(err)[:60]})")
            return done
        valid = {str(r["id"]) for r in chunk}
        con.executemany("UPDATE notes SET category=?, keywords=? WHERE id=?",
                        [(it["category"], json.dumps([k.strip() for k in it["keywords"] if k.strip()][:3]), int(it["id"]))
                         for it in out["items"] if it["id"] in valid])
        con.commit()
        done += len(out["items"])
        print(f"categorize: {done}/{len(rows)}", flush=True)
    return done
