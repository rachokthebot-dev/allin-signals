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
BOOKS = ("year", "live")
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
            f"content='width=device-width, initial-scale=1'><link rel='icon' href='data:,'><title>{e(title)}</title><style>{CSS}</style></head>"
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


NAV = ("<nav class='top'><a href='index.html'>Portfolios</a><a href='weeks/index.html'>Weekly decisions</a>"
       "<a href='quotes.html'>Quotes</a><a href='topics.html'>Topics</a><a href='methodology.html'>Methodology</a>"
       "<a href='https://github.com/rachokthebot-dev/allin-signals'>Code</a></nav>")


def share(x):
    return "–" if x is None else f"{x * 100:.0f}%"


def ties_txt(n):
    return f" ({n} ties)" if n else ""


def gate_note(gate, year):
    if gate and gate.get("passes"):
        return "The rating method passed a strict out-of-sample test, so the calls are shown as trade suggestions."
    diff = (year["book"] - year["spy"]) if year["book"] is not None else None
    lead = f"Over the last year the calls added {diff * 100:+.1f} points on top of the S&P 500. " if diff is not None else ""
    return (lead + "But in a strict test on 2025 data the top-rated calls did not beat the market by enough to rule out "
            "luck, so treat everything here as ideas, not advice. A monthly check keeps testing it on new episodes.")


def quotes_page(qs):
    from .categorize import CATEGORIES, OTHER
    cats = [c for c in CATEGORIES + [OTHER] if any(q["category"] == c for q in qs)]
    slot = {c: i + 1 for i, c in enumerate(CATEGORIES)}               # fixed order -> fixed color, never cycled
    speakers = sorted({q["speaker"] for q in qs if q["speaker"]}, key=lambda x: -sum(q["speaker"] == x for q in qs))
    initials = lambda n: "".join(w[0] for w in (n or "?").split()[:2]).upper()
    chips = [f"<button class='chip' data-c='' aria-pressed='true'><span>All</span><b>{len(qs)}</b></button>"]
    chips += [f"<button class='chip' data-c='{e(c)}' aria-pressed='false'><i class='dot c{slot.get(c, 0)}'></i>"
              f"<span>{e(c)}</span><b>{sum(q['category'] == c for q in qs)}</b></button>" for c in cats]
    opts = "".join(f"<option>{e(x)}</option>" for x in speakers)
    items, month = [], None
    for q in qs:
        m = q["date"][:7]
        if m != month:
            month = m
            items.append(f"</div><h2 class='month'>{dt.date.fromisoformat(q['date']).strftime('%B %Y')}</h2><div class='grid'>")
        c = q["category"]
        items.append(
            f"<article class='card' data-c='{e(c)}' data-s='{e(q['speaker'])}'><i class='bar c{slot.get(c, 0)}'></i>"
            f"<div class='meta'><span class='tag'><i class='dot c{slot.get(c, 0)}'></i>{e(c)}</span>"
            f"<span>{dt.date.fromisoformat(q['date']).strftime('%b %d')}</span></div>"
            f"<div class='qm' aria-hidden='true'>&ldquo;</div><blockquote>{e(q['text'])}</blockquote>"
            f"<div class='who'><span class='avatar'>{e(initials(q['speaker']))}</span><div><b>{e(q['speaker'])}</b>"
            f"<a href='weeks/{e(q['date'])}.html'>{e(q['episode'])}</a></div></div></article>")
    grid = "".join(items)[len("</div>"):] + "</div>"
    css = CSS + """nav.top{display:flex;gap:16px;flex-wrap:wrap;font-size:14px;margin:0 0 18px}
:root{--c1:#2a78d6;--c2:#eb6834;--c3:#1baf7a;--c4:#eda100;--c5:#e87ba4;--c6:#008300;--c7:#6250d6;--c0:#898781}
@media (prefers-color-scheme:dark){:root{--c1:#3987e5;--c2:#d95926;--c3:#199e70;--c4:#c98500;--c5:#d55181;--c6:#0ca30c;--c7:#9085e9}}
.c1{background:var(--c1)}.c2{background:var(--c2)}.c3{background:var(--c3)}.c4{background:var(--c4)}.c5{background:var(--c5)}.c6{background:var(--c6)}.c7{background:var(--c7)}.c0{background:var(--c0)}
.filters{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:14px 0 6px}
.chip{display:inline-flex;align-items:center;gap:7px;font:inherit;font-size:13px;border:1px solid var(--ring);background:var(--card);
 color:var(--ink2);border-radius:999px;padding:5px 12px;cursor:pointer} .chip b{font-weight:600;color:var(--muted)}
.chip[aria-pressed=true]{color:var(--ink);border-color:var(--ink2);font-weight:600}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;flex:none}
select{font:inherit;font-size:13px;padding:5px 10px;border-radius:999px;border:1px solid var(--ring);background:var(--card);color:var(--ink2)}
h2.month{font-size:15px;color:var(--ink2);font-weight:600;margin:26px 0 10px;letter-spacing:.02em;text-transform:uppercase}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:14px}
.card{position:relative;background:var(--card);border:1px solid var(--ring);border-radius:14px;padding:16px 18px 14px 22px;
 display:flex;flex-direction:column;gap:10px;overflow:hidden}
.card .bar{position:absolute;left:0;top:0;bottom:0;width:5px}
.meta{display:flex;justify-content:space-between;align-items:center;font-size:12px;color:var(--muted)}
.tag{display:inline-flex;align-items:center;gap:6px;color:var(--ink2);font-weight:600}
blockquote{margin:0;font-size:17px;line-height:1.5}
.qm{font-family:Georgia,serif;font-size:44px;line-height:.5;height:16px;color:var(--muted);opacity:.55;margin-top:4px}
.who{display:flex;gap:10px;align-items:center;margin-top:auto;font-size:13px} .who b{display:block;font-weight:600}
.who a{color:var(--muted);text-decoration:none;display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:240px}
.who a:hover{text-decoration:underline}
.avatar{width:34px;height:34px;border-radius:50%;background:var(--line);color:var(--ink2);display:grid;place-items:center;font-weight:650;font-size:12px;flex:none}
.count{color:var(--muted);font-size:13px;margin:4px 0 0}"""
    js = """<script>
let cat='', spk='';
const apply=()=>{let n=0;document.querySelectorAll('.card').forEach(c=>{const on=(!cat||c.dataset.c===cat)&&(!spk||c.dataset.s===spk);c.style.display=on?'':'none';n+=on});
 document.querySelectorAll('h2.month').forEach(h=>{const g=h.nextElementSibling;h.style.display=[...g.children].some(c=>c.style.display!=='none')?'':'none';g.style.display=h.style.display});
 document.getElementById('count').textContent=n+' quote'+(n===1?'':'s');};
document.querySelectorAll('.chip').forEach(b=>b.onclick=()=>{document.querySelectorAll('.chip').forEach(x=>x.setAttribute('aria-pressed','false'));
 b.setAttribute('aria-pressed','true');cat=b.dataset.c;apply();});
document.getElementById('spk').onchange=e=>{spk=e.target.value;apply();};apply();
</script>"""
    body = (f"{NAV}<h1>Notable quotes</h1><p class='sub'>The most memorable lines from each weekly episode over the last "
            f"year, picked out and sorted into topics by the AI model that reads the transcripts. "
            f"<a href='topics.html'>See how topics evolve →</a></p>"
            f"<div class='filters'>{''.join(chips)}</div>"
            f"<div class='filters'><select id='spk' aria-label='Speaker'><option value=''>All speakers</option>{opts}</select>"
            f"<span class='count' id='count'></span></div>{grid}{js}")
    return page("All-In signals · quotes", body).replace(f"<style>{CSS}</style>", f"<style>{css}</style>")


def topics_page(T):
    css = CSS + """nav.top{display:flex;gap:16px;flex-wrap:wrap;font-size:14px;margin:0 0 18px}
:root{--c1:#2a78d6;--c2:#eb6834;--c3:#1baf7a;--c4:#eda100;--c5:#e87ba4;--c6:#008300;--c7:#6250d6;--c8:#898781;--grid:#e1e0d9;--axis:#c3c2b7}
@media (prefers-color-scheme:dark){:root{--c1:#3987e5;--c2:#d95926;--c3:#199e70;--c4:#c98500;--c5:#d55181;--c6:#0ca30c;--c7:#9085e9;--grid:#2c2c2a;--axis:#383835}}
svg{display:block;overflow:visible} svg text{fill:var(--muted);font-size:11px;font-variant-numeric:tabular-nums}
.legend{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0}
.lg{display:inline-flex;align-items:center;gap:7px;font:inherit;font-size:13px;border:1px solid var(--ring);background:var(--card);color:var(--ink2);border-radius:999px;padding:4px 11px;cursor:pointer}
.lg[aria-pressed=true]{color:var(--ink);border-color:var(--ink2);font-weight:600}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;flex:none}
.cloud{display:flex;flex-wrap:wrap;gap:6px 14px;align-items:baseline;line-height:1.25;padding:6px 0}
.kw{display:inline-flex;align-items:center;gap:6px;background:none;border:0;padding:2px 4px;border-radius:6px;font-family:inherit;color:var(--ink);cursor:pointer}
.kw:hover,.kw:focus{background:var(--line);outline:none} .kw[aria-pressed=true]{background:var(--line);box-shadow:inset 0 -2px 0 var(--ink2)}
.kw.dim{opacity:.25}
.panel{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.2fr);gap:18px} @media (max-width:760px){.panel{grid-template-columns:1fr}}
.item{border-bottom:1px solid var(--line);padding:8px 0;font-size:14px} .item .muted{font-size:12px}
.kind{display:inline-block;font-size:11px;font-weight:600;color:var(--ink2);border:1px solid var(--ring);border-radius:6px;padding:0 6px;margin-right:6px}
#tip{position:fixed;pointer-events:none;background:var(--card);border:1px solid var(--ring);border-radius:8px;padding:8px 10px;font-size:13px;max-width:300px;box-shadow:0 4px 18px rgba(0,0,0,.12);display:none;z-index:9;color:var(--ink)}
#tip .r{display:flex;gap:8px;align-items:center} #tip .v{font-weight:650;min-width:34px;text-align:right}"""
    js = r"""<script>
const T = /*DATA*/null, NS="http://www.w3.org/2000/svg", $=id=>document.getElementById(id);
const col = i => `var(--c${i+1})`, mon = m => new Date(m+"-15").toLocaleDateString("en-US",{month:"short",year:"2-digit"});
const cats = T.categories.map((c,i)=>({c,i})).filter(o=>T.mix.some(r=>r[o.i]>0));
function h(t,a={},p,x){const e=t.startsWith("svg:")?document.createElementNS(NS,t.slice(4)):document.createElement(t);for(const[k,v]of Object.entries(a))e.setAttribute(k,v);if(x!=null)e.textContent=x;if(p)p.appendChild(e);return e}
const tip=$("tip");function show(ev,title,rows){tip.replaceChildren();h("div",{style:"color:var(--ink2);margin-bottom:4px"},tip,title);
 for(const[v,k,c]of rows){const r=h("div",{class:"r"},tip);if(c)h("span",{class:"dot",style:`background:${c}`},r);h("span",{class:"v"},r,v);h("span",{style:"color:var(--ink2)"},r,k)}
 tip.style.display="block";tip.style.left=Math.min(ev.clientX+14,innerWidth-tip.offsetWidth-8)+"px";tip.style.top=Math.min(ev.clientY+14,innerHeight-tip.offsetHeight-8)+"px"}
const hide=()=>tip.style.display="none";
let focusCat=null, focusKw=null;

function timeline(){const el=$("timeline");el.replaceChildren();
 const W=900,H=300,m={l:40,r:12,t:10,b:28},n=T.months.length,X=i=>m.l+i*(W-m.l-m.r)/(n-1),Y=v=>H-m.b-v*(H-m.t-m.b);
 const svg=h("svg:svg",{viewBox:`0 0 ${W} ${H}`,width:"100%",role:"img","aria-label":"Share of conversation by topic, by month"},el);
 [0,.25,.5,.75,1].forEach(v=>{h("svg:line",{x1:m.l,x2:W-m.r,y1:Y(v),y2:Y(v),stroke:"var(--grid)","stroke-width":1},svg);h("svg:text",{x:m.l-6,y:Y(v)+4,"text-anchor":"end"},svg,Math.round(v*100)+"%")});
 const tot=T.mix.map(r=>r.reduce((a,b)=>a+b,0)||1);let base=T.months.map(()=>0);
 for(const o of cats){const top=base.map((b,i)=>b+T.mix[i][o.i]/tot[i]);
  const d="M"+top.map((v,i)=>`${X(i)},${Y(v)}`).join("L")+"L"+base.map((v,i)=>`${X(i)},${Y(v)}`).reverse().join("L")+"Z";
  h("svg:path",{d,fill:col(o.i),opacity:focusCat===null||focusCat===o.i?(focusCat===null?.85:1):.15,stroke:"var(--card)","stroke-width":1.5},svg);base=top}
 T.months.forEach((mm,i)=>{h("svg:text",{x:X(i),y:H-8,"text-anchor":"middle"},svg,mon(mm)+(i===n-1&&T.eps[i]<3?" *":""))});
 const cross=h("svg:line",{y1:m.t,y2:H-m.b,stroke:"var(--ink2)","stroke-width":1,visibility:"hidden"},svg);
 const hit=h("svg:rect",{x:m.l,y:m.t,width:W-m.l-m.r,height:H-m.t-m.b,fill:"transparent"},svg);
 hit.addEventListener("pointermove",ev=>{const b=svg.getBoundingClientRect(),x=(ev.clientX-b.left)*W/b.width,i=Math.max(0,Math.min(n-1,Math.round((x-m.l)/((W-m.l-m.r)/(n-1)))));
  cross.setAttribute("x1",X(i));cross.setAttribute("x2",X(i));cross.setAttribute("visibility","visible");
  show(ev,`${mon(T.months[i])} · ${T.eps[i]} episode${T.eps[i]===1?"":"s"} · ${tot[i]} items`,cats.slice().reverse().map(o=>[Math.round(T.mix[i][o.i]/tot[i]*100)+"%",`${o.c} (${T.mix[i][o.i]})`,col(o.i)]))});
 hit.addEventListener("pointerleave",()=>{cross.setAttribute("visibility","hidden");hide()});}

function legend(){const el=$("legend");el.replaceChildren();
 for(const o of cats){const b=h("button",{class:"lg","aria-pressed":String(focusCat===o.i)},el);h("span",{class:"dot",style:`background:${col(o.i)}`},b);b.append(o.c);
  b.onclick=()=>{focusCat=focusCat===o.i?null:o.i;timeline();legend();cloud()}}}

function cloud(){const el=$("cloud");el.replaceChildren();const max=Math.max(...T.keywords.map(k=>k.n));
 for(const k of T.keywords.slice().sort((a,b)=>a.k.localeCompare(b.k))){const ci=T.categories.indexOf(k.cat);
  const b=h("button",{class:"kw"+(focusCat!==null&&ci!==focusCat?" dim":""),"aria-pressed":String(focusKw===k),style:`font-size:${13+19*Math.sqrt(k.n/max)}px`},el);
  h("span",{class:"dot",style:`background:${col(ci)}`},b);b.append(k.k);
  b.title=`${k.k}: ${k.n} mentions`;b.onclick=()=>{focusKw=k;cloud();detail()}}}

function detail(){const el=$("detail");el.replaceChildren();const k=focusKw;if(!k){h("p",{class:"muted"},el,"Click a keyword to see when it came up and what was said.");return}
 const ci=T.categories.indexOf(k.cat),wrap=h("div",{class:"panel"},el),left=h("div",{},wrap),right=h("div",{},wrap);
 h("h3",{style:"margin:0 0 2px"},left,k.k);h("div",{class:"muted"},left,`${k.n} mentions · mostly ${k.cat}`);
 const W=420,H=170,m={l:26,r:6,t:14,b:24},n=T.months.length,bw=Math.min(22,(W-m.l-m.r)/n-4),mx=Math.max(...k.months,1);
 const svg=h("svg:svg",{viewBox:`0 0 ${W} ${H}`,width:"100%",role:"img","aria-label":`Mentions of ${k.k} by month`},left);
 h("svg:line",{x1:m.l,x2:W-m.r,y1:H-m.b,y2:H-m.b,stroke:"var(--axis)","stroke-width":1},svg);
 k.months.forEach((v,i)=>{const x=m.l+i*(W-m.l-m.r)/n+((W-m.l-m.r)/n-bw)/2,hgt=v/mx*(H-m.t-m.b);
  if(v){h("svg:path",{d:`M${x},${H-m.b}V${H-m.b-hgt+Math.min(4,hgt)}q0,-${Math.min(4,hgt)} ${Math.min(4,bw/2)},-${Math.min(4,hgt)}H${x+bw-Math.min(4,bw/2)}q${Math.min(4,bw/2)},0 ${Math.min(4,bw/2)},${Math.min(4,hgt)}V${H-m.b}Z`,fill:col(ci)},svg);
   h("svg:text",{x:x+bw/2,y:H-m.b-hgt-4,"text-anchor":"middle",style:"fill:var(--ink2)"},svg,v)}
  if(i%2===0)h("svg:text",{x:x+bw/2,y:H-6,"text-anchor":"middle"},svg,mon(T.months[i]))});
 h("div",{class:"muted"},right,"Most recent mentions");
 for(const it of k.items){const d=h("div",{class:"item"},right);h("span",{class:"kind"},d,{quote:"Quote",takeaway:"Takeaway",attention:"Discussed"}[it.kind]);
  d.append(it.kind==="quote"?`“${it.text}”`:it.text);const f=h("div",{class:"muted"},d);
  if(it.speaker)f.append(it.speaker+" · ");h("a",{href:`weeks/${it.date}.html`},f,`${it.episode} (${it.date})`)}}
timeline();legend();cloud();detail();
</script>"""
    body = (f"{NAV}<h1>Topics</h1><p class='sub'>What the hosts talk about, and how that changes over time. Based on "
            f"{T['n_items']} items from the last year's episodes: the topics discussed at length, the key takeaways and "
            f"the notable quotes, each tagged with a topic and keywords by the AI model that reads the transcripts.</p>"
            f"<section><h2>How the conversation shifts</h2><div class='muted'>Share of each month's conversation by topic. "
            f"Hover to see the numbers; click a topic to highlight it (and its keywords below).</div>"
            f"<div class='legend' id='legend'></div><div id='timeline'></div>"
            f"<div class='muted'>* partial month: only one episode so far.</div></section>"
            f"<section><h2>Keyword cloud</h2><div class='muted'>The {len(T['keywords'])} most frequent keywords; size shows "
            f"how often they came up, the dot their main topic. Click one.</div><div class='cloud' id='cloud'></div></section>"
            f"<section id='detailsec'><h2>Keyword over time</h2><div id='detail'></div></section>"
            f"<div id='tip' role='status'></div>"
            + js.replace("/*DATA*/null", json.dumps(T).replace("</", "<\\/")))
    return page("All-In signals · topics", body).replace(f"<style>{CSS}</style>", f"<style>{css}</style>")


def methodology_page(con, gate, books, models):
    year = books["year"]
    n_eps = con.execute("SELECT count(*) FROM episodes WHERE is_weekly=1 AND status='extracted' AND published>=?",
                        (ANALYSIS_START,)).fetchone()[0]
    n_calls = con.execute("SELECT count(*) FROM claims c JOIN episodes e ON e.id=c.episode_id WHERE e.published>=?"
                          " AND c.first_claim_id IS NULL", (ANALYSIS_START,)).fetchone()[0]
    g = gate or {}
    M, P, F = g.get("market", {}), g.get("placebo", {}), g.get("factor", {})
    audit_f = ROOT / "data" / "audit" / "result.json"
    audit = json.loads(audit_f.read_text()) if audit_f.exists() else None
    f1 = lambda x: "–" if x is None else f"{x:.1f}"
    mrows = "".join(
        f"<tr><td>{e(m['model'])}</td><td class='num'>{m['valid']}</td><td class='num'>{'–' if m['minutes'] is None else m['minutes']}</td>"
        f"<td class='num'>{f1(m['complete'])} <span class='muted'>vs {f1(m['base_complete'])}</span></td>"
        f"<td class='num'>{f1(m['precise'])} <span class='muted'>vs {f1(m['base_precise'])}</span></td>"
        f"<td class='num'>{f1(m['takeaways'])} <span class='muted'>vs {f1(m['base_takeaways'])}</span></td>"
        f"<td class='num'>{share(m['faithful'])}</td>"
        f"<td class='num'>{m['wins']}/{m['n']}{ties_txt(m['ties'])}</td></tr>" for m in models)
    body = f"""{NAV}<h1>Methodology</h1>
<p class='sub'>How the podcast's predictions become a portfolio, how we test whether they actually work, and how the
AI models doing the reading compare.</p>

<section><h2>1. The question</h2><p>The All-In hosts often talk about where markets are heading: software stocks will
rebound, chips are overpriced, rates will fall. Are those calls better than chance, and better than just owning the
S&amp;P 500? We test every call, not just the memorable ones, because remembering only the hits makes anyone look prescient.</p></section>

<section><h2>2. From audio to calls</h2><ul>
<li><b>Episodes:</b> every weekly episode since December 2023 ({n_eps} so far). Interviews and specials are excluded.</li>
<li><b>Transcription:</b> the audio is transcribed on a local computer (OpenAI's open Whisper model), and a second
model (pyannote) separates the speakers so each sentence is attributed to the right person.</li>
<li><b>Extraction:</b> an AI model (Claude, from Anthropic) reads each transcript and lists every concrete,
testable market call: who said it, which way (beats or lags the market), which stock or sector, how confident they
sounded, and how the other hosts reacted. To avoid hindsight it never sees the episode's date or title, and it
never judges whether a call worked. Prices do that. So far: {n_calls} distinct calls.</li>
<li><b>Instruments:</b> sector calls map to a fixed list of 34 sector ETFs (software → IGV, chips → SMH, …),
written before any testing and never changed. Calls on one company use its stock.</li></ul></section>

<section><h2>3. Rating each call on the day</h2>
<p>Each call gets a score using only what was known on the day it was made:</p>
<table><tr><th>Ingredient</th><th>What it captures</th></tr>
<tr><td>Speaker's track record</td><td>How that person's past calls in the same area (tech, macro, energy…) did,
counting only calls whose time horizon had already run out, shrunk toward zero when there are few.</td></tr>
<tr><td>Contrarian</td><td>A bonus for going against the last three months' trend (buying after a fall).</td></tr>
<tr><td>Conviction &amp; specificity</td><td>"I'm buying" counts more than "might"; a named stock more than a vague theme.</td></tr>
<tr><td>Other hosts &amp; conflicts</td><td>Whether the others agreed, and whether the speaker said they own it.</td></tr></table>
<p>The weights were tuned on December 2023 to December 2024 only. Calls in the top 20% of that period's scores are
<b>Act</b> (they go into the portfolio); the next 20% are <b>Watch</b>.</p></section>

<section><h2>4. The portfolios</h2><ul>
<li><b>Core plus tilts:</b> the portfolio is 100% S&amp;P 500 (SPY). Each Act call becomes a small tilt: up to 10% for a
"will beat the market" call (paid for by holding less SPY) and up to 5% for a "will lag" call (short the stock, hold
more SPY). So the portfolio beats the S&amp;P 500 exactly when the calls are right.</li>
<li><b>Market-wide calls</b> (the whole market, bonds, the dollar) are bets against cash, so they raise or lower total exposure.</li>
<li><b>Rules, applied the same way every week:</b> enter at Monday's open after the episode; exit at the call's stated
horizon (6 months by default); exit early if the same speaker reverses or a later top-rated call disagrees; extend if
the speaker repeats it; stop out if it falls behind the market by more than twice its usual swing. At most 15 calls at once.</li>
<li><b>Started a year ago</b> replays these rules week by week from {portfolio.YEAR_START}: {pct(year['book'])} vs the S&amp;P 500's
{pct(year['spy'])}. <b>Start today</b> holds the suggestions from the latest episode.</li></ul></section>

<section><h2>5. Does it really work? The strict test</h2>
<p>A good-looking backtest can be luck or hindsight, so the rules were frozen and fingerprinted (a SHA-256 hash, emailed
to have an outside timestamp) before testing on 2025 calls that the tuning never saw. The top-rated calls had to pass all three:</p>
<table><tr><th>Check</th><th>Result</th><th>Needed</th></tr>
<tr><td>Beat the market</td><td>{pct(M.get('mean_excess'))}/yr, {M.get('hit', 0) * 100:.0f}% right, {g.get('n_act', '–')} calls; chance it's luck p = {M.get('p', 0):.2f}</td><td>&gt; +5%/yr, &gt; 55%, p &lt; 0.05</td></tr>
<tr><td>Beat random guessing</td><td>beat {P.get('share_beaten', 0) * 100:.0f}% of 1,000 portfolios with the same calls but random directions</td><td>beat 95%</td></tr>
<tr><td>Skill, not just tech exposure</td><td>{pct(F.get('mean_alpha'))}/yr after removing Big Tech, chip and momentum exposure; p = {F.get('p', 0):.2f}</td><td>&gt; 0, p &lt; 0.05</td></tr></table>
<p><b>Verdict: {'passed' if g.get('passes') else 'not passed'}.</b> The calls point the right way, but 21 calls are too few to rule
out luck, so this site shows ideas, not advice. Each month the same test runs on calls made after the freeze; if they pass,
the site switches to trade suggestions. Technical detail and all assumption tests: <a href='evidence.html'>evidence report</a>.</p></section>

<section><h2>6. Which AI should read the transcripts? Local models vs Claude</h2>
<p>Reading a 90-minute transcript (about 25,000 words) and pulling out every call is the step that needs real judgment.
We compared free models running on a 32 GB Mac mini with Claude on the same 5 episodes, same instructions and same
output format. The reference is the Claude model used in production (Anthropic's mid-size model). A larger
Claude model acted as a blinded judge: it saw two extractions labelled A and B in random order and scored them 1–10.</p>
<table><tr><th>Model</th><th>Valid output</th><th>Minutes / episode</th><th>Calls found</th><th>Calls testable</th>
<th>Insights</th><th>Quotes really in transcript</th><th>Judge preferred it</th></tr>{mrows}
<tr><td>Claude, mid-size (production reference)</td><td class='num'>5/5</td><td class='num'>~0.5</td><td colspan='5' class='muted'>reference: its scores appear after "vs" in each row</td></tr></table>
<p class='muted'>Scores are the judge's 1–10 ratings, the model's score vs the reference's in the same comparison.
"Quotes really in transcript" checks mechanically whether each quoted line appears in the transcript, which catches
made-up quotes. One caveat: the judge is itself a Claude model, so the row comparing the two Claude models may favour its own family.</p>
<p><b>What we learned:</b> none of the local models matched Claude. The best, Gemma 4 31B, attributes speakers
well but finds only about a third of the calls and needs about 16 minutes per episode on this computer, because the
model plus a long transcript doesn't fit in 32 GB of memory. Inkling 2 Mini often failed to produce valid output and
sometimes invented quotes. Among the Claude models, the larger one did no better than the mid-size production
model (2 wins, 2 losses, 1 tie, identical average scores), so the faster, cheaper mid-size model stays the reader.</p></section>

<section><h2>7. Could the AI be cheating with hindsight?</h2>
<p>Claude's training data runs past 2025, so it might unconsciously pick out calls that later turned out right. To
check, a model with different training (Gemma 4 31B) re-read 10 episodes, and we compared calls only Claude found with
calls both found.
{'' if not audit else f"Only {audit['n_both'] + audit['n_claude_only']} of those calls had finished their horizon: Claude-only calls were right {audit['hit_claude_only'] * 100:.0f}% of the time vs {audit['hit_both'] * 100:.0f}% for calls both found (p = {audit['p_claude_only_better']:.2f})."}
That is too few to tell, so the result is <b>inconclusive</b>. Details: <a href='audit.html'>extraction audit</a>.</p></section>

<section><h2>8. Limitations</h2><ul>
<li>Small numbers: a few dozen top-rated calls per year. Single big winners can dominate.</li>
<li>The weights were tuned on 2024, so the first year of any longer replay is partly in-sample.</li>
<li>Paper results ignore trading costs, taxes and the margin needed for short positions.</li>
<li>The AI reader can misattribute or miss calls. Every call and quote links back to its episode in the weekly pages.</li></ul></section>
"""
    return page("All-In signals · methodology", body).replace(
        f"<style>{CSS}</style>", f"<style>{CSS}nav.top{{display:flex;gap:16px;flex-wrap:wrap;font-size:14px;margin:0 0 18px}}"
        f"section ul{{padding-left:20px}} section li{{margin:6px 0}}</style>")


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
    from . import public
    books = {b: public.book_view(con, px, b, today) for b in BOOKS}
    latest = eps[-1]
    honest = gate_note(gate, books["year"])
    data = {"generated": dt.datetime.now().strftime("%b %d, %Y"), "books": books, "honest": honest,
            "latest": {"date": latest["published"], "title": latest["title"]}}
    tpl = (Path(__file__).with_name("site_index.html")).read_text()
    (DOCS / "index.html").write_text(tpl.replace("/*DATA*/null", json.dumps(data, default=float).replace("</", "<\\/")))
    from . import categorize
    categorize.categorize(con, portfolio.YEAR_START)           # new quotes only; failure leaves them as "Other"
    (DOCS / "quotes.html").write_text(quotes_page(public.quotes(con, portfolio.YEAR_START)))
    (DOCS / "topics.html").write_text(topics_page(public.topics_data(con, portfolio.YEAR_START)))
    (DOCS / "methodology.html").write_text(methodology_page(con, gate, books, public.model_comparison()))
    ev = sorted((ROOT / "data" / "reports").glob("evidence-*.html"))
    if ev:
        shutil.copy(ev[-1], DOCS / "evidence.html")
    (DOCS / ".nojekyll").write_text("")
    return DOCS
