"""Sort notable quotes into a few plain-language categories (Claude, in small batches; never blocks the site)."""
import json

from . import llm

CATEGORIES = ["AI & technology", "Markets & investing", "Economy & policy", "Politics & government",
              "Business & leadership", "World & geopolitics", "Science, health & society"]
OTHER = "Other"

PROMPT = """Assign each podcast quote to exactly one category, the one a general reader would look under:
{cats}

Quotes (id<TAB>speaker<TAB>quote):
{rows}
"""
SCHEMA = {"type": "object", "required": ["items"], "properties": {"items": {"type": "array", "items": {
    "type": "object", "required": ["id", "category"],
    "properties": {"id": {"type": "string"}, "category": {"enum": CATEGORIES}}}}}}


def categorize(con, since: str, batch: int = 80) -> int:
    rows = con.execute("SELECT n.id, n.speaker, n.text FROM notes n JOIN episodes e ON e.id=n.episode_id"
                       " WHERE n.kind='quote' AND n.category IS NULL AND e.published>=?", (since,)).fetchall()
    done = 0
    for i in range(0, len(rows), batch):
        chunk = rows[i:i + batch]
        listing = "\n".join(f"{r['id']}\t{r['speaker']}\t{r['text']}" for r in chunk)
        try:
            out = llm.ask(PROMPT.format(cats="\n".join(f"- {c}" for c in CATEGORIES), rows=listing), SCHEMA)
        except llm.LLMError as err:                       # usage limit etc.: show as Other for now, retry next build
            print(f"categorize: Claude unavailable ({str(err)[:60]})")
            return done
        valid = {str(r["id"]) for r in chunk}
        con.executemany("UPDATE notes SET category=? WHERE id=?",
                        [(it["category"], int(it["id"])) for it in out["items"] if it["id"] in valid])
        con.commit()
        done += len(out["items"])
    return done
