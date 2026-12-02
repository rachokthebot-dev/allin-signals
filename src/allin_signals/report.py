"""Weekly email: top calls, takeaways & quotes, watch list, scorecard, matured calls."""
import datetime as dt
import html
import json

from . import attention, portfolio, score
from .config import DATA

CSS = """
body{font:15px/1.5 -apple-system,Segoe UI,Helvetica,Arial,sans-serif;color:#1d1d1f;max-width:680px;margin:auto;padding:16px}
h1{font-size:22px;margin:0 0 4px} h2{font-size:17px;margin:28px 0 8px;border-bottom:1px solid #e5e5e5;padding-bottom:4px}
.sub{color:#6e6e73;font-size:13px} .card{border:1px solid #e5e5e5;border-radius:10px;padding:12px 14px;margin:10px 0}
.q{color:#424245;font-style:italic;margin:6px 0} .tag{display:inline-block;font-size:12px;padding:1px 8px;border-radius:9px;background:#f2f2f7;margin-right:4px}
.long{background:#e3f6e8;color:#1b7f3b} .short{background:#fde8e8;color:#b42318}
table{border-collapse:collapse;width:100%;font-size:13px} td,th{padding:4px 6px;border-bottom:1px solid #f0f0f0;text-align:left}
td.n,th.n{text-align:right} .pos{color:#1b7f3b} .neg{color:#b42318}
"""


def e(s) -> str:
    return html.escape(str(s if s is not None else ""))


def pct(x, signed=True) -> str:
    if x is None:
        return "–"
    cls = "pos" if x > 0 else "neg" if x < 0 else ""
    return f'<span class="{cls}">{x * 100:+.1f}%</span>' if signed else f"{x * 100:.0f}%"


def clock(t) -> str:
    if t is None:
        return ""
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


def gate_passes() -> bool:
    """Trade suggestions only after Gate B passed (allin validate writes data/gate.json)."""
    f = DATA / "gate.json"
    return f.exists() and json.loads(f.read_text()).get("passes", False)


def imessage_summary(con, today: dt.date | None = None) -> str:
    """2-4 lines for the phone; the email has the detail."""
    today = today or dt.date.today()
    ep = latest_episode(con, today)
    if not ep:
        return "All-In signals: no new weekly episode."
    by_id = {r["id"]: r for r in score.primary(con)}
    thr = portfolio.threshold(con)
    calls = sorted((by_id[r["id"]] for r in con.execute(
        "SELECT id FROM claims WHERE episode_id=? AND first_claim_id IS NULL", (ep["id"],)) if r["id"] in by_id),
        key=lambda c: -(c["ex_ante"] or 0))
    top = [c for c in calls if (c["ex_ante"] or 0) >= thr][:3]
    label = "opportunities" if gate_passes() else "top ideas (unvalidated)"
    lines = [f"New All-In: {ep['title'][:80]}"]
    if top:
        lines.append(f"{len(top)} {label}: " + "; ".join(
            f"{c['direction']} {c['instrument']} ({c['speaker'].split()[-1]})" for c in top))
    else:
        lines.append(f"{len(calls)} calls, none cleared the bar.")
    lines.append("Full report in your email.")
    return "\n".join(lines)


def latest_episode(con, today: dt.date):
    return con.execute("SELECT * FROM episodes WHERE is_weekly=1 AND status='extracted'"
                       " AND published>=? ORDER BY published DESC LIMIT 1",
                       ((today - dt.timedelta(days=8)).isoformat(),)).fetchone()


def _why(c, rec, thr) -> str:
    bits = []
    if rec:
        bits.append(f"{e(score.speaker_group(c['speaker']))} on {e(score.category(c['theme']))}: "
                    f"{rec['n']} past calls, {rec['hit_rate'] * 100:.0f}% hit, "
                    f"{rec['ann_excess'] * 100:+.1f}%/yr vs benchmark")
    else:
        bits.append("no track record yet in this category")
    if c["contrarian"] and c["contrarian"] > 1.15:
        bits.append(f"contrarian: instrument {pct(c['trailing_3m'])} vs benchmark in the last 3 months")
    bits.append(f"conviction {c['conviction']}/3")
    if c["reaction"] in ("disagree", "mixed"):
        bits.append(f"other hosts {c['reaction']}")
    if c["has_stake"]:
        bits.append("speaker has a stake")
    return " · ".join(bits)


def build(con, today: dt.date | None = None) -> tuple[str, str]:
    today = today or dt.date.today()
    ep = latest_episode(con, today)
    rows = score.primary(con)
    by_id = {r["id"]: r for r in rows}
    shrink = score.Params().shrink
    recs = {(r["speaker"], r["category"]): r
            for r in score.track_records(rows, today.isoformat(), shrink)}
    thr = portfolio.threshold(con)
    parts = [f"<style>{CSS}</style>"]
    subject = "All-In signals: "

    if ep:
        subject += ep["title"][:70]
        parts.append(f"<h1>{e(ep['title'])}</h1><div class='sub'>Episode of {ep['published']} · "
                     f"paper trades enter at Monday's open</div>")
        claims = [by_id[c["id"]] for c in con.execute(
            "SELECT id FROM claims WHERE episode_id=? AND first_claim_id IS NULL", (ep["id"],))
            if c["id"] in by_id]
        claims.sort(key=lambda c: -(c["ex_ante"] or 0))
        top = [c for c in claims if (c["ex_ante"] or 0) >= thr][:3]
        pos = {p["claim_id"]: p for p in con.execute("SELECT * FROM positions WHERE book='live'")}

        trades = gate_passes()
        if trades:
            parts.append("<h2>Opportunities</h2>")
        else:
            parts.append("<h2>Top calls (ideas only)</h2><p class='sub'>The on-the-day score has not passed "
                         "validation on held-out data, so these are ranked ideas, not trade suggestions. "
                         "Paper positions are still tracked to keep building the record.</p>")
        if not top:
            parts.append("<p>No call cleared the bar this week.</p>")
        for c in top:
            rec = recs.get((score.speaker_group(c["speaker"]), score.category(c["theme"])))
            p = pos.get(c["id"])
            trade = (f"Paper {p['side']} {e(p['instrument'])}, {p['weight'] * 100:.0f}% of the book, "
                     f"until {p['exit_due']}") if p else "Not traded (book full or duplicate)"
            parts.append(
                f"<div class='card'><span class='tag {c['direction']}'>{c['direction'].upper()}</span>"
                f"<span class='tag'>{e(c['instrument'])}</span><span class='tag'>score {c['ex_ante']:.2f}</span>"
                f"<div><b>{e(c['claim'])}</b></div>"
                f"<div class='q'>“{e(c['quote'])}” — {e(c['speaker'])} at {clock(c['ts'])}</div>"
                f"<div class='sub'>{_why(c, rec, thr)}</div>"
                + (f"<div><b>{trade}</b></div>" if trades else "") + "</div>")

        notes = con.execute("SELECT * FROM notes WHERE episode_id=? ORDER BY kind, ts", (ep["id"],)).fetchall()
        parts.append("<h2>Key takeaways</h2><ul>")
        parts += [f"<li>{e(n['text'])} <span class='sub'>— {e(n['speaker'])} {clock(n['ts'])}</span></li>"
                  for n in notes if n["kind"] == "takeaway"]
        parts.append("</ul><h2>Quotes</h2>")
        parts += [f"<p class='q'>“{e(n['text'])}” <span class='sub'>— {e(n['speaker'])} {clock(n['ts'])}</span></p>"
                  for n in notes if n["kind"] == "quote"]

        parts.append("<h2>Watch</h2>")
        ts = [t for t in attention.topics(con) if t["published"] == ep["published"]]
        early = [t for t in ts if t["novel"] and t["quiet"]]
        if early:
            parts.append("<p><b>New on the show, still quiet in public</b> (Wikipedia views at or "
                         "below their 1-year norm):</p><ul>")
            parts += [f"<li>{e(t['topic'])}</li>" for t in early]
            parts.append("</ul>")
        rate = attention.early_rate(attention.topics(con))
        if rate.get("n"):
            parts.append(f"<p class='sub'>Historically, {rate['rate'] * 100:.0f}% of topics new on the "
                         f"show saw public attention rise ≥1.5× in the next 90 days (n={rate['n']}).</p>")
        rest = [c for c in claims if c not in top][:6]
        if rest:
            parts.append("<p><b>Other calls (below the bar)</b></p><ul>")
            parts += [f"<li><span class='tag {c['direction']}'>{c['direction']}</span>{e(c['instrument'])}: "
                      f"{e(c['claim'])} <span class='sub'>— {e(c['speaker'])}, score {c['ex_ante']:.2f}</span></li>"
                      for c in rest]
            parts.append("</ul>")
    else:
        subject += "no new episode this week (scorecard)"
        parts.append("<h1>No new weekly episode</h1><div class='sub'>Scorecard only.</div>")

    parts.append("<h2>Scorecard</h2><table><tr><th>Book</th><th class='n'>Return</th>"
                 "<th class='n'>SPY</th><th class='n'>Open</th><th>Since</th></tr>")
    for book in ("live", "backtest"):
        n = portfolio.nav(con, book, today)
        if n.empty:
            continue
        opn = con.execute("SELECT count(*) FROM positions WHERE book=? AND exit_date IS NULL",
                          (book,)).fetchone()[0]
        parts.append(f"<tr><td>{'Paper (live)' if book == 'live' else 'Backtest replay'}</td>"
                     f"<td class='n'>{pct(n['nav'].iloc[-1] - 1)}</td><td class='n'>{pct(n['spy'].iloc[-1] - 1)}</td>"
                     f"<td class='n'>{opn}</td><td>{n.index[0].date()}</td></tr>")
    parts.append("</table>")
    board = [r for r in recs.values() if r["n"] >= 5][:8]
    if board:
        parts.append("<p><b>Best track records</b> (matured calls, ≥5 per cell)</p><table><tr><th>Speaker</th>"
                     "<th>Category</th><th class='n'>Calls</th><th class='n'>Hit</th><th class='n'>Excess/yr</th></tr>")
        parts += [f"<tr><td>{e(r['speaker'])}</td><td>{e(r['category'])}</td><td class='n'>{r['n']}</td>"
                  f"<td class='n'>{pct(r['hit_rate'], False)}</td><td class='n'>{pct(r['ann_excess'])}</td></tr>"
                  for r in board]
        parts.append("</table>")

    week_ago = (today - dt.timedelta(days=7)).isoformat()
    matured = [r for r in rows if r["matured"] and week_ago < r["exit_date"] <= today.isoformat()]
    parts.append("<h2>Calls that matured this week</h2>")
    if matured:
        parts.append("<ul>")
        parts += [f"<li>{'✅' if r['excess'] > 0 else '❌'} {e(r['speaker'])} ({r['published']}): "
                  f"{e(r['claim'])} — {e(r['instrument'])} {r['direction']}, {pct(r['excess'])} vs benchmark</li>"
                  for r in matured]
        parts.append("</ul>")
    else:
        parts.append("<p class='sub'>None this week.</p>")
    parts.append("<p class='sub'>Paper trading only. Not investment advice. Calls are extracted by "
                 "Claude and scored against prices; scores use only information available on the day.</p>")
    body = "\n".join(parts)
    (DATA / "reports").mkdir(exist_ok=True)
    (DATA / "reports" / f"{today.isoformat()}.html").write_text(body)
    return subject, body
