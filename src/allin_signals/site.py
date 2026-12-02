"""Static site for GitHub Pages (docs/): dashboard, one page per weekly episode, evidence, audit.

Weekly pages are the decision log: every call with its tier and score, and what each paper
portfolio did that week (opened / closed with reason / extended), with holdings afterwards.
"""
import datetime as dt
import html
import json
import shutil
from pathlib import Path

from . import dashboard, market, portfolio
from .config import ANALYSIS_START, ROOT

DOCS = ROOT / "docs"
BOOKS = ("inception", "live")
DISCLAIMER = ("Paper trading only, not investment advice. Calls are extracted by Claude from public "
              "All-In podcast episodes (short quotes for reference, with attribution); prices from Yahoo.")

CSS = """
:root{color-scheme:light dark;--bg:#f9f9f7;--card:#fcfcfb;--ink:#0b0b0b;--ink2:#52514e;--muted:#898781;--line:#e1e0d9;
--ring:rgba(11,11,11,.10);--long:#2a78d6;--short:#eb6834;--good:#006300;--bad:#b42318;--act:#0ca30c;--watch:#fab219}
@media (prefers-color-scheme:dark){:root{--bg:#0d0d0d;--card:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;--line:#2c2c2a;
--ring:rgba(255,255,255,.10);--long:#3987e5;--short:#d95926;--good:#0ca30c;--bad:#e66767}}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:980px;margin:0 auto;padding:24px 20px 60px} a{color:var(--ink2)}
h1{font-size:22px;margin:4px 0} h2{font-size:17px;margin:0 0 8px}
.sub,.muted{color:var(--ink2);font-size:14px} .muted{color:var(--muted);font-size:13px}
section{background:var(--card);border:1px solid var(--ring);border-radius:12px;padding:16px 18px;margin:14px 0}
table{border-collapse:collapse;width:100%;font-size:13px} th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--ink2);font-weight:600} td.num{text-align:right;font-variant-numeric:tabular-nums}
.long{color:var(--long);font-weight:600} .short{color:var(--short);font-weight:600}
.pos{color:var(--good)} .neg{color:var(--bad)}
tr.Act td:first-child{box-shadow:inset 3px 0 0 var(--act)} tr.Watch td:first-child{box-shadow:inset 3px 0 0 var(--watch)}
.q{color:var(--ink2);font-style:italic} .pager{display:flex;justify-content:space-between;font-size:14px}
.banner{border:1px solid var(--ring);border-left:4px solid var(--watch);border-radius:8px;padding:8px 12px;font-size:14px}
"""


def e(x):
    return html.escape("" if x is None else str(x))


def pct(x):
    return "–" if x is None else f"{x * 100:+.1f}%"


def clock(t):
    if t is None:
        return ""
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


def vs_spy(px, p):
    """A closed position's result as the bet it was: its return minus SPY's, minus borrow on shorts."""
    if not (p["entry_px"] and p["exit_px"]):
        return None
    sign = 1 if p["side"] == "long" else -1
    years = (dt.date.fromisoformat(p["exit_date"]) - dt.date.fromisoformat(p["entry_date"])).days / 365.25
    borrow = 0.01 * years if sign < 0 else 0
    if (p["bench"] or "SPY") == "CASH":
        return sign * (p["exit_px"] / p["entry_px"] - 1) - borrow
    _, s0 = px.first_open_on_or_after("SPY", p["entry_date"])
    _, s1 = px.close_on_or_before("SPY", p["exit_date"])
    return sign * ((p["exit_px"] / p["entry_px"] - 1) - (s1 / s0 - 1)) - borrow


def score_txt(x):
    return "–" if x is None else f"{x:.2f}"


def price_txt(x):
    return "" if x is None else f" ({x:.2f})"


def side(s):
    return f"<span class='{s}'>{'▲' if s == 'long' else '▼'} {s}</span>"


def page(title, body):
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' "
            f"content='width=device-width, initial-scale=1'><title>{e(title)}</title><style>{CSS}</style></head>"
            f"<body><main>{body}<p class='muted'>{e(DISCLAIMER)}</p></main></body></html>")


def weekly_page(con, ep, prev_ep, next_ep, cuts, px, gate):
    monday = market.entry_date(ep["published"])
    next_monday = market.entry_date(next_ep["published"]) if next_ep else dt.date.today() + dt.timedelta(days=1)
    calls = con.execute("SELECT * FROM claims WHERE episode_id=? ORDER BY ex_ante DESC NULLS LAST, ts",
                        (ep["id"],)).fetchall()
    rows = []
    for c in calls:
        t = "Repeat" if c["first_claim_id"] else dashboard.tier(c["ex_ante"], cuts)
        inst = portfolio.instrument(c, px) or "–"
        rows.append(f"<tr class='{t}'><td>{t}</td><td>{e(c['speaker'])}</td><td>{side(c['direction'])}</td>"
                    f"<td>{e(inst)}</td><td>{e(c['claim'])}<div class='muted'>“{e(c['quote'])}” · at {clock(c['ts'])}</div></td>"
                    f"<td class='num'>{score_txt(c['ex_ante'])}</td></tr>")
    books = []
    for b in BOOKS:
        if ep["published"] < portfolio.BOOK_STARTS[b]:
            continue
        opened = con.execute("SELECT p.*, c.speaker FROM positions p JOIN claims c ON c.id=p.claim_id WHERE p.book=?"
                             " AND p.entry_date=?", (b, monday.isoformat())).fetchall()
        closed = con.execute("SELECT * FROM positions WHERE book=? AND exit_date>=? AND exit_date<?",
                             (b, monday.isoformat(), next_monday.isoformat())).fetchall()
        extended = con.execute("SELECT * FROM positions WHERE book=? AND note LIKE ?",
                               (b, f"%extended {ep['published']}%")).fetchall()
        holding = con.execute("SELECT * FROM positions WHERE book=? AND entry_date<=? AND (exit_date IS NULL OR exit_date>=?)"
                              " ORDER BY weight DESC", (b, monday.isoformat(), next_monday.isoformat())).fetchall()
        acts = [f"<li>Opened {side(p['side'])} <b>{e(p['instrument'])}</b>, {p['weight'] * 100:.0f}% of the book, "
                f"at Monday's open{price_txt(p['entry_px'])}; call by {e(p['speaker'])}; due {e(p['exit_due'])}</li>"
                for p in opened]
        for p in closed:
            r = vs_spy(px, p)
            acts.append(f"<li>Closed {side(p['side'])} <b>{e(p['instrument'])}</b> on {e(p['exit_date'])} "
                        f"({e(p['exit_reason'] or 'due')}): <span class='{'pos' if (r or 0) >= 0 else 'neg'}'>{pct(r)}</span> vs {'cash' if p['bench'] == 'CASH' else 'SPY'}</li>")
        acts += [f"<li>Extended {side(p['side'])} <b>{e(p['instrument'])}</b> to {e(p['exit_due'])} (same speaker reaffirmed)</li>"
                 for p in extended]
        acts += [f"<li>Not taken: {side(k['direction'])} {e(k['speaker'])}'s Act call: {e(k['reason'])}</li>"
                 for k in con.execute("SELECT s.reason, c.direction, c.speaker FROM skips s JOIN claims c ON c.id=s.claim_id"
                                      " WHERE s.book=? AND c.episode_id=?", (b, ep["id"]))]
        a = portfolio.allocation(holding)
        hold = (f"<tr><td><b>SPY (core)</b></td><td>core</td><td class='num'><b>{a['spy'] * 100:.0f}%</b></td><td></td><td></td></tr>"
                + "".join(f"<tr><td>{e(p['instrument'])}</td><td>{side(p['side'])}</td>"
                          f"<td class='num'>{'' if p['side'] == 'long' else '−'}{p['weight'] * 100:.0f}%</td>"
                          f"<td>{e(p['entry_date'])}</td><td>{e(p['exit_due'])}</td></tr>" for p in holding))
        split = (f"<div class='muted'>Split: SPY core {a['spy'] * 100:.0f}% · long calls {a['long'] * 100:.0f}% · "
                 f"short calls −{a['short'] * 100:.0f}% · net {a['net'] * 100:.0f}%</div>")
        books.append(f"<section><h2>{e(dashboard.BOOK_LABELS[b])}</h2><div class='muted'>SPY core + tilts: each position "
                     f"is an over- or underweight vs SPY.</div>"
                     f"<ul>{''.join(acts) or '<li>No changes this week.</li>'}</ul>"
                     f"<div class='muted'>Holdings during the week of {monday}:</div>{split}"
                     f"<table><tr><th>Instrument</th><th>Side</th><th>Size</th><th>Entered</th><th>Due</th></tr>{hold}</table></section>")
    notes = con.execute("SELECT * FROM notes WHERE episode_id=? ORDER BY kind, ts", (ep["id"],)).fetchall()
    take = "".join(f"<li>{e(n['text'])} <span class='muted'>— {e(n['speaker'])} {clock(n['ts'])}</span></li>"
                   for n in notes if n["kind"] == "takeaway")
    quotes = "".join(f"<p class='q'>“{e(n['text'])}” <span class='muted'>— {e(n['speaker'])}</span></p>"
                     for n in notes if n["kind"] == "quote")
    prev_link = f"<a href='{prev_ep['published']}.html'>← previous week</a>" if prev_ep else ""
    next_link = f"<a href='{next_ep['published']}.html'>next week →</a>" if next_ep else ""
    pager = (f"<div class='pager'><span>{prev_link}</span>"
             f"<span><a href='../index.html'>Dashboard</a> · <a href='index.html'>All weeks</a></span>"
             f"<span>{next_link}</span></div>")
    mode = ("Advice mode: ideas only (strict Gate B failed on 2025 held-out calls). The paper portfolios still follow "
            "the Act tier so the record keeps building.") if not (gate and gate.get("passes")) else \
        "Advice mode: trade suggestions (Gate B passed)."
    body = (f"{pager}<h1>{e(ep['title'])}</h1><div class='sub'>Episode of {e(ep['published'])} · decisions take effect at "
            f"Monday {monday}'s open</div><p class='banner'>{e(mode)}</p>"
            f"<section><h2>Calls ({len(calls)})</h2><div class='muted'>Act ≥ {cuts[1]:.2f} opens a paper position · "
            f"Watch ≥ {cuts[0]:.2f} · repeats extend the speaker's own open position.</div>"
            f"<table><tr><th>Tier</th><th>Speaker</th><th>Side</th><th>Instrument</th><th>Call</th><th>Score</th></tr>"
            f"{''.join(rows) or '<tr><td colspan=6>No market calls this week.</td></tr>'}</table></section>"
            f"{''.join(books)}<section><h2>Key takeaways</h2><ul>{take}</ul>{quotes}</section>{pager}")
    return page(f"All-In signals · {ep['published']}", body)


def build(con, today: dt.date | None = None) -> Path:
    today = today or dt.date.today()
    for b in BOOKS:
        portfolio.run(con, b, today)
    px = market.Prices(con)
    cuts = dashboard.tier_cuts(con)
    gate_f = ROOT / "data" / "gate.json"
    gate = json.loads(gate_f.read_text()) if gate_f.exists() else None
    eps = con.execute("SELECT * FROM episodes WHERE is_weekly=1 AND status='extracted' AND published>=?"
                      " ORDER BY published", (ANALYSIS_START,)).fetchall()
    (DOCS / "weeks").mkdir(parents=True, exist_ok=True)
    for i, ep in enumerate(eps):
        prev_ep, next_ep = eps[i - 1] if i else None, eps[i + 1] if i + 1 < len(eps) else None
        (DOCS / "weeks" / f"{ep['published']}.html").write_text(weekly_page(con, ep, prev_ep, next_ep, cuts, px, gate))
    items = "".join(f"<tr><td><a href='{e(ep['published'])}.html'>{e(ep['published'])}</a></td><td>{e(ep['title'])}</td>"
                    f"<td class='num'>{con.execute('SELECT count(*) FROM claims WHERE episode_id=?', (ep['id'],)).fetchone()[0]}</td></tr>"
                    for ep in reversed(eps))
    (DOCS / "weeks" / "index.html").write_text(page("All-In signals · weekly log",
        "<a href='../index.html'>← Dashboard</a><h1>Weekly decision log</h1><table><tr><th>Episode</th><th>Title</th>"
        f"<th>Calls</th></tr>{items}</table>"))
    links = [["Weekly decision log", "weeks/index.html"], ["Evidence report", "evidence.html"]]
    if (DOCS / "audit.html").exists():
        links.append(["Extraction audit", "audit.html"])
    links.append(["Source code", "https://github.com/rachokthebot-dev/allin-signals"])
    dashboard.build(con, today, books=BOOKS, dest=DOCS / "index.html", links=links)
    ev = sorted((ROOT / "data" / "reports").glob("evidence-*.html"))
    if ev:
        shutil.copy(ev[-1], DOCS / "evidence.html")
    (DOCS / ".nojekyll").write_text("")
    return DOCS
