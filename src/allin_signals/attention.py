"""Early attention: did the show dig into a topic before the public caught on?

Public attention = daily English Wikipedia pageviews of the topic's article (GDELT throttles).
lead_ratio = mean views in the 90 days after the episode / mean views in the 60 days before.
A topic that is new on the show (not discussed in the prior 26 weeks) with lead_ratio >= 1.5
counts as an early call.
"""
import datetime as dt
import json
import time
import urllib.error
import urllib.parse
import urllib.request

import pandas as pd

API = ("https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/"
       "all-access/user/{a}/daily/20190101/{end}")
EARLY = 1.5
NOVELTY_WEEKS = 26


UA = "allin-signals/0.1 (personal research script; podcast topic attention study)"


def _fetch(article: str, tries: int = 4) -> list[tuple[str, int]] | None:
    """Daily views, [] if the article has no data, None if the request kept failing."""
    url = API.format(a=urllib.parse.quote(article.replace(" ", "_"), safe=""),
                     end=dt.date.today().strftime("%Y%m%d"))
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                items = json.load(r)["items"]
            return [(f"{x['timestamp'][:4]}-{x['timestamp'][4:6]}-{x['timestamp'][6:8]}", x["views"])
                    for x in items]
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return []
            time.sleep(5 * 2 ** i)          # 429: back off
        except Exception:
            time.sleep(5 * 2 ** i)
    return None


WIKI_API = "https://en.wikipedia.org/w/api.php?"


def _wiki_get(params: dict) -> dict:
    req = urllib.request.Request(WIKI_API + urllib.parse.urlencode({**params, "format": "json"}),
                                 headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def resolve(title: str, topic: str) -> str | None:
    """Exact article title: follow redirects; if missing, take the top search hit for the title,
    then for the topic phrase."""
    try:
        q = _wiki_get({"action": "query", "titles": title, "redirects": 1})
        page = next(iter(q["query"]["pages"].values()))
        if "missing" not in page and "invalid" not in page:
            return page["title"]
        for term in (title, topic):
            hits = _wiki_get({"action": "query", "list": "search", "srsearch": term, "srlimit": 1})
            if hits["query"]["search"]:
                return hits["query"]["search"][0]["title"]
    except Exception:
        return None
    return None


def resolve_titles(con):
    """Rewrite each attention note's wiki title to a real article (once per distinct title)."""
    rows = con.execute("SELECT DISTINCT wiki, text FROM notes WHERE kind='attention' AND wiki IS NOT NULL"
                       " AND wiki NOT IN (SELECT DISTINCT article FROM pageviews)").fetchall()
    for r in rows:
        real = resolve(r["wiki"], r["text"])
        if real and real != r["wiki"]:
            con.execute("UPDATE notes SET wiki=? WHERE kind='attention' AND wiki=?", (real, r["wiki"]))
        time.sleep(0.1)
    con.commit()


def refresh(con):
    resolve_titles(con)
    articles = {r[0] for r in con.execute("SELECT DISTINCT wiki FROM notes WHERE kind='attention'"
                                          " AND wiki IS NOT NULL")}
    have = dict(con.execute("SELECT article, max(date) FROM pageviews GROUP BY article"))
    cutoff = (dt.date.today() - dt.timedelta(days=3)).isoformat()
    for a in sorted(articles):
        if have.get(a, "") >= cutoff:
            continue
        rows = _fetch(a)
        if rows:                          # never wipe good data on a failed request
            con.execute("DELETE FROM pageviews WHERE article=?", (a,))
            con.executemany("INSERT INTO pageviews VALUES (?,?,?)", [(a, d, v) for d, v in rows])
            con.commit()
        time.sleep(1.0)


def _views(con) -> dict[str, pd.Series]:
    df = pd.read_sql("SELECT * FROM pageviews", con, parse_dates=["date"])
    return {a: g.set_index("date")["views"].sort_index() for a, g in df.groupby("article")}


def lead_ratio(v: pd.Series, day: dt.date) -> float | None:
    d = pd.Timestamp(day)
    before = v[(v.index >= d - pd.Timedelta(days=60)) & (v.index < d)]
    after = v[(v.index > d) & (v.index <= d + pd.Timedelta(days=90))]
    if len(before) < 30 or len(after) < 60 or before.mean() <= 0:
        return None
    return float(after.mean() / before.mean())


def quiet(v: pd.Series, day: dt.date) -> bool | None:
    """Live use: is public attention still at or below its 1-year norm?"""
    d = pd.Timestamp(day)
    year = v[(v.index > d - pd.Timedelta(days=365)) & (v.index <= d)]
    recent = v[(v.index > d - pd.Timedelta(days=14)) & (v.index <= d)]
    if len(year) < 180 or not len(recent):
        return None
    return bool(recent.mean() <= 1.2 * year.median())


def topics(con) -> list[dict]:
    """Every attention topic with novelty, lead ratio (if the window has passed) and quietness."""
    rows = con.execute("SELECT n.text, n.wiki, n.themes, e.published, e.title FROM notes n"
                       " JOIN episodes e ON e.id=n.episode_id WHERE n.kind='attention'"
                       " ORDER BY e.published").fetchall()
    views = _views(con)
    seen: dict[str, dt.date] = {}
    out = []
    for r in rows:
        day = dt.date.fromisoformat(r["published"])
        key = r["wiki"] or r["text"].lower()
        prev = seen.get(key)
        novel = prev is None or (day - prev).days > NOVELTY_WEEKS * 7
        seen[key] = day
        v = views.get(r["wiki"])
        out.append({"topic": r["text"], "wiki": r["wiki"], "published": r["published"],
                    "episode": r["title"], "themes": json.loads(r["themes"]), "novel": novel,
                    "lead_ratio": lead_ratio(v, day) if v is not None else None,
                    "quiet": quiet(v, day) if v is not None else None})
    return out


def early_rate(ts: list[dict]) -> dict:
    """Of novel topics whose 90-day window has passed, how often did public attention rise?"""
    done = [t for t in ts if t["novel"] and t["lead_ratio"] is not None]
    if not done:
        return {"n": 0}
    early = [t for t in done if t["lead_ratio"] >= EARLY]
    return {"n": len(done), "early": len(early), "rate": len(early) / len(done),
            "examples": sorted(early, key=lambda t: -t["lead_ratio"])[:10]}
