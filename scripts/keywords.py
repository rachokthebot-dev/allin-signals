"""Keywords from the full transcripts of every weekly episode -> data/keywords.json (used by the Topics page).

1. spaCy finds candidates in each transcript: named entities and 2-3 word noun phrases.
2. The ~400 most frequent candidates (the list only, never transcripts) go to Claude in one call, which
   merges variants, assigns a type (person / company / place / topic) and drops filler and the hosts.
3. Counts are aggregated per episode, month and year.

  uv run --extra nlp python scripts/keywords.py
"""
import collections
import json
import re
import time

import spacy

from allin_signals import db, llm
from allin_signals.config import DATA, HOSTS

ENT = {"PERSON", "ORG", "GPE", "NORP", "PRODUCT", "EVENT", "LAW", "FAC", "LOC"}
STOP_EDGE = {"a", "an", "the", "this", "that", "these", "those", "my", "your", "our", "their", "his", "her", "its",
             "some", "any", "all", "every", "no", "other", "same", "such", "what", "which", "who", "one", "kind",
             "sort", "lot", "bunch", "couple", "way", "thing", "things", "stuff", "something", "anything", "everything"}
TYPES = ["person", "company", "place", "topic"]


def candidates(doc):
    for e in doc.ents:
        if e.label_ in ENT:
            t = re.sub(r"^(the|a)\s+", "", e.text.strip(), flags=re.I).replace("’s", "").replace("'s", "").strip(" .,")
            if 2 <= len(t) <= 40 and not t.isdigit():
                yield t
    for nc in doc.noun_chunks:
        toks = [t for t in nc if not t.is_punct]
        while toks and (toks[0].lower_ in STOP_EDGE or toks[0].is_stop or toks[0].pos_ in ("DET", "PRON", "NUM")):
            toks = toks[1:]
        while toks and (toks[-1].is_stop or toks[-1].pos_ in ("PRON", "NUM")):
            toks = toks[:-1]
        if 2 <= len(toks) <= 3 and all(t.is_alpha for t in toks):
            yield " ".join(t.lemma_.lower() if t.pos_ == "NOUN" else t.text for t in toks)


def main():
    con = db.connect()
    eps = con.execute("SELECT DISTINCT e.id, e.published, e.title FROM episodes e JOIN segments s ON s.episode_id=e.id"
                      " WHERE e.is_weekly=1 ORDER BY e.published").fetchall()
    nlp = spacy.load("en_core_web_sm")
    nlp.max_length = 3_000_000
    per_ep = {}
    t0 = time.time()
    for i, ep in enumerate(eps, 1):
        text = " ".join(r[0] for r in con.execute("SELECT text FROM segments WHERE episode_id=? ORDER BY start", (ep["id"],)))
        chunks = [text[j:j + 100_000] for j in range(0, len(text), 100_000)]
        c = collections.Counter()
        for doc in nlp.pipe(chunks, batch_size=4):
            c.update(candidates(doc))
        per_ep[ep["id"]] = c
        if i % 20 == 0:
            print(f"{i}/{len(eps)} episodes, {time.time() - t0:.0f}s", flush=True)

    # case-insensitive totals and document frequency
    total, dfreq, forms = collections.Counter(), collections.Counter(), collections.defaultdict(collections.Counter)
    for c in per_ep.values():
        for k, n in c.items():
            total[k.lower()] += n
            forms[k.lower()][k] += n
        for k in {x.lower() for x in c}:
            dfreq[k] += 1
    cands = [k for k, _ in total.most_common() if dfreq[k] >= 4][:450]
    listing = "\n".join(f"{forms[k].most_common(1)[0][0]}\t{total[k]}\t{dfreq[k]}" for k in cands)
    hosts = ", ".join(HOSTS)
    prompt = f"""Below are candidate keywords found by software in transcripts of a weekly business, tech and politics
podcast hosted by {hosts} (nicknames: Chamath, J-Cal, Jason, Sacks, Freeberg, besties). Format: text<TAB>mentions<TAB>episodes.

For each candidate return:
- canonical: one clean display name, merging variants of the same thing to the same canonical string
  (e.g. "Elon", "Musk", "Elon Musk" -> "Elon Musk"; "US", "U.S.", "America", "United States" -> "United States";
  "Fed", "Federal Reserve" -> "Federal Reserve"; "open ai" -> "OpenAI"). Title Case for names, lower case for topics.
- type: person, company (companies, funds, institutions, products), place (countries, cities, states, regions) or topic.
- keep: false for the hosts themselves, filler or too-generic phrases (e.g. "big deal", "good point", "next year",
  "first time", "AI" alone, "people"), numbers and dates; true otherwise.

Candidates:
{listing}
"""
    schema = {"type": "object", "required": ["items"], "properties": {"items": {"type": "array", "items": {
        "type": "object", "required": ["text", "canonical", "type", "keep"],
        "properties": {"text": {"type": "string"}, "canonical": {"type": "string"}, "type": {"enum": TYPES},
                       "keep": {"type": "boolean"}}}}}}
    cache = DATA / "keywords_mapping.json"
    if cache.exists():
        out = json.loads(cache.read_text())
    else:
        out = llm.ask(prompt, schema)
        cache.write_text(json.dumps(out, indent=1))
    # Which words: spaCy + Claude. How often: direct text matching of every variant in every transcript,
    # because entity detection misses names inconsistently (e.g. found "Anthropic" in 2026 but not 2024).
    variants = collections.defaultdict(set)
    types = {}
    for it in out["items"]:
        if it["keep"]:
            variants[it["canonical"]].update({it["text"], it["canonical"]})
            types.setdefault(it["canonical"], it["type"])
    patterns = {}
    for name, vs in variants.items():
        alts = sorted({v for v in vs if len(v) >= 2}, key=len, reverse=True)
        if types[name] == "topic":
            alts = sorted({v.lower() for v in alts} | {v.lower() + "s" for v in alts if not v.endswith("s")}, key=len, reverse=True)
            patterns[name] = re.compile(r"(?<![\w-])(?:" + "|".join(re.escape(a) for a in alts) + r")(?![\w-])", re.I)
        else:   # names: exact capitalisation (Whisper capitalises names), so "apple"/"slack"/"meta" as words don't count
            patterns[name] = re.compile(r"(?<![\w-])(?:" + "|".join(re.escape(a) for a in alts) + r")(?:'s|’s)?(?![\w-])")
    agg = collections.defaultdict(lambda: {"type": None, "n": 0, "eps": collections.Counter(), "years": collections.Counter(),
                                           "months": collections.Counter()})
    meta = {ep["id"]: ep for ep in eps}
    for eid in per_ep:
        ep = meta[eid]
        text = " ".join(r[0] for r in con.execute("SELECT text FROM segments WHERE episode_id=? ORDER BY start", (eid,)))
        for name, pat in patterns.items():
            n = len(pat.findall(text))
            if not n:
                continue
            a = agg[name]
            a["type"] = types[name]
            a["n"] += n
            a["eps"][eid] += n
            a["years"][ep["published"][:4]] += n
            a["months"][ep["published"][:7]] += n
    years = collections.Counter(ep["published"][:4] for ep in eps)
    months = sorted({ep["published"][:7] for ep in eps})
    words = []
    for name, a in sorted(agg.items(), key=lambda kv: -kv[1]["n"])[:220]:
        top = sorted(a["eps"].items(), key=lambda kv: -kv[1])[:6]
        words.append({"k": name, "type": a["type"], "n": a["n"], "episodes": len(a["eps"]),
                      "years": dict(a["years"]), "months": [a["months"].get(m, 0) for m in months],
                      "top": [{"date": meta[e]["published"], "title": meta[e]["title"], "n": n} for e, n in top]})
    res = {"generated": time.strftime("%Y-%m-%d"), "episodes": len(eps), "first": eps[0]["published"],
           "last": eps[-1]["published"], "years": dict(years), "months": months,
           "month_eps": [sum(1 for ep in eps if ep["published"][:7] == m) for m in months], "words": words}
    (DATA / "keywords.json").write_text(json.dumps(res))
    print("words:", len(words), "| top:", [(w["k"], w["type"], w["n"]) for w in words[:15]])


if __name__ == "__main__":
    main()
