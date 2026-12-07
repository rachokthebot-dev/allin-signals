import argparse
import dataclasses
import datetime as dt
import json
import traceback

from . import db, feed
from .config import ANALYSIS_START, CONFIG, DATA, TRAIN_END


SITE_URL = "https://rachokthebot-dev.github.io/allin-signals/"


def pilot_ids() -> list[str]:
    return [l.strip() for l in (CONFIG / "pilot.txt").read_text().splitlines()
            if l.strip() and not l.startswith("#")]


def episodes(con, which: str, status: str | None = None):
    q = "SELECT * FROM episodes WHERE is_weekly=1"
    if status:
        q += f" AND status='{status}'"
    rows = {r["id"]: r for r in con.execute(q + " ORDER BY published")}
    if which == "pilot":
        return [rows[i] for i in pilot_ids() if i in rows]
    if which == "latest":                    # newest first: the weekly job
        return list(reversed(rows.values()))
    if which == "recent":                    # the analysis window, newest first
        return [r for r in reversed(rows.values()) if r["published"] >= ANALYSIS_START]
    if which == "all":                       # pilot first, then everything else oldest-first
        ids = [i for i in pilot_ids() if i in rows] + [i for i in rows if i not in pilot_ids()]
        return [rows[i] for i in ids]
    return [rows[i] for i in which.split(",") if i in rows]


def cmd_sync(args):
    con = db.connect()
    n = feed.sync(con)
    total, weekly = con.execute("SELECT count(*), sum(is_weekly) FROM episodes").fetchone()
    print(f"{n} new episodes; {total} total, {weekly} weekly shows")


def diarization_available() -> bool:
    from huggingface_hub import hf_hub_download
    from .transcribe import DIARIZE_MODEL
    try:
        hf_hub_download(DIARIZE_MODEL, "config.yaml")
        return True
    except Exception:
        return False


def cmd_transcribe(args):
    from . import transcribe
    con = db.connect()
    ok = diarization_available()
    if not ok:
        print("speaker model not accessible yet: running Whisper only")
    eps = episodes(con, args.which, "new")[: args.limit]
    for n, ep in enumerate(eps, 1):
        try:
            res = transcribe.run(con, ep, diarize_ok=ok)
            print(f"[{n}/{len(eps)}] {ep['published']} {res}: {ep['title'][:60]}", flush=True)
        except Exception:
            print(f"[{n}/{len(eps)}] {ep['published']} FAILED", flush=True)
            traceback.print_exc()


def cmd_extract(args):
    from . import extract, llm
    con = db.connect()
    eps = episodes(con, args.which, "transcribed")[: args.limit]
    for n, ep in enumerate(eps, 1):
        try:
            k = extract.run(con, ep)
            print(f"[{n}/{len(eps)}] {ep['published']} {k} claims: {ep['title'][:60]}", flush=True)
        except llm.UsageLimit as e:
            print(f"usage limit reached, stopping; rerun later to continue ({e})", flush=True)
            return
        except Exception:
            print(f"[{n}/{len(eps)}] {ep['published']} FAILED", flush=True)
            traceback.print_exc()


def params_path():
    return DATA / "params.json"


def load_params():
    from .score import Params
    p = params_path()
    return Params(**json.loads(p.read_text())) if p.exists() else Params()


def cmd_score(args):
    """Repeats -> realized scores -> (optionally) tune on training window -> ex-ante scores."""
    from . import score
    con = db.connect()
    score.dedupe(con)
    n = score.realize(con)
    rows = score.primary(con)
    if args.tune:
        p, info = score.tune(rows)
        params_path().write_text(json.dumps(dataclasses.asdict(p), indent=1))
        print("tuned on calls up to", TRAIN_END, info, p)
    p = load_params()
    why = {}
    score.store_ex_ante(con, score.ex_ante(rows, p, why), why)
    print(f"{n} instrument scores for {len(rows)} original calls")


def cmd_validate(args):
    """Gate B: ex-ante quintiles on the training window and on the held-out window."""
    from . import score
    con = db.connect()
    rows = score.primary(con)
    s = score.ex_ante(rows, load_params())
    res = {}
    for name, a, b in (("train", ANALYSIS_START, TRAIN_END), ("held-out", "2025-01-01", "2099-01-01")):
        res[name] = score.evaluate(rows, s, a, b)
        print(name, json.dumps(res[name], indent=1))
    print("(original lenient check; the decision comes from `allin gate`)")


def cmd_attention(args):
    from . import attention
    con = db.connect()
    attention.refresh(con)
    r = attention.early_rate(attention.topics(con))
    print(f"novel topics with a full 90-day window: {r.get('n', 0)}, early: {r.get('early', 0)}")
    for t in r.get("examples", []):
        print(f"  {t['published']} {t['lead_ratio']:.1f}x  {t['topic']} ({t['wiki']})")


def cmd_portfolio(args):
    from . import portfolio
    con = db.connect()
    opened = portfolio.run(con, args.book)
    n = portfolio.nav(con, args.book)
    print(f"{args.book}: opened {len(opened)}; "
          + (f"NAV {n['nav'].iloc[-1]:.3f} vs SPY {n['spy'].iloc[-1]:.3f}" if not n.empty else "no NAV yet"))


def cmd_report(args):
    from . import report
    subject, _ = report.build(db.connect())
    print(subject, "->", DATA / "reports" / f"{dt.date.today().isoformat()}.html")


def cmd_email(args):
    from . import mailer, report
    con = db.connect()
    today = dt.date.today().isoformat()
    if con.execute("SELECT 1 FROM emails WHERE sent_on=?", (today,)).fetchone() and not args.force:
        print("already sent today")
        return
    subject, _ = report.build(con)
    res = mailer.send(subject, DATA / "reports" / f"{today}.html")
    print(res)
    if res.get("sent"):
        ep = report.latest_episode(con, dt.date.today())
        con.execute("INSERT OR REPLACE INTO emails VALUES (?,?,?)",
                    (today, ep["id"] if ep else None, res.get("id")))
        con.commit()


def cmd_weekly(args):
    """Saturday job: new episode -> transcript -> calls -> scores -> live book -> email."""
    for step, a in ((cmd_sync, {}), (cmd_transcribe, {"which": "latest", "limit": 2}),
                    (cmd_extract, {"which": "latest", "limit": 2}), (cmd_score, {"tune": False}),
                    (cmd_attention, {}), (cmd_portfolio, {"book": "live"}),
                    (cmd_portfolio, {"book": "backtest"}), (cmd_email, {"force": False})):
        print(f"== {step.__name__}", flush=True)
        try:
            step(argparse.Namespace(**a))
        except Exception:
            traceback.print_exc()


def cmd_alert(args):
    """On release: new weekly episode -> transcript -> calls -> scores -> paper book -> email + iMessage."""
    from . import extract, mailer, portfolio, report, transcribe
    con = db.connect()
    feed.sync(con)
    since = (dt.date.today() - dt.timedelta(days=args.days)).isoformat()
    eps = con.execute("SELECT * FROM episodes WHERE is_weekly=1 AND published>=? AND id NOT IN"
                      " (SELECT episode_id FROM alerts) ORDER BY published", (since,)).fetchall()
    if not eps:
        print("no new weekly episode")
        return
    ok = diarization_available()
    for ep in eps:
        print(f"== {ep['published']} {ep['title'][:70]}", flush=True)
        if ep["status"] == "new":
            transcribe.run(con, ep, diarize_ok=ok)
        ep = con.execute("SELECT * FROM episodes WHERE id=?", (ep["id"],)).fetchone()
        if ep["status"] == "transcribed":
            print(f"   {extract.run(con, ep)} calls extracted", flush=True)
    cmd_score(argparse.Namespace(tune=False))
    for b in ("inception", "live"):
        portfolio.run(con, b)
    today = dt.date.today()
    latest = max(e["published"] for e in eps)
    try:                                       # publish first so the email's links work; never fatal
        cmd_site(argparse.Namespace(publish=True, message=f"Week of {latest}: {len(eps)} new episode(s)"))
    except Exception:
        traceback.print_exc()
    ids = [e["id"] for e in eps]
    already = con.execute(f"SELECT 1 FROM emails WHERE episode_id IN ({','.join('?' * len(ids))})", ids).fetchone()
    if already:
        print("email already sent for this episode; not sending again")
        res = {"sent": True}
    else:
        subject, _ = report.build(con, today)
        res = mailer.send(subject, DATA / "reports" / f"{today.isoformat()}.html")
        print("email:", res)
    if res.get("sent"):                        # record at once: nothing after this may cause a resend
        stamp = dt.datetime.now().isoformat(timespec="minutes")
        con.executemany("INSERT OR IGNORE INTO alerts VALUES (?,?)", [(i, stamp) for i in ids])
        con.execute("INSERT OR IGNORE INTO emails VALUES (?,?,?)", (stamp, latest_id(eps), res.get("id")))
        con.commit()
    sms = report.imessage_summary(con, today) + f"\nDashboard: {SITE_URL}\nThis week: {SITE_URL}weeks/{latest}.html"
    print("imessage:", mailer.imessage(sms))


def latest_id(eps):
    return max(eps, key=lambda e: e["published"])["id"]


def cmd_preregister(args):
    """Freeze the rules: hash the scoring/gate code and criteria, store it, email it (external timestamp)."""
    from . import gate, mailer
    from .config import ROOT
    f = DATA / "preregistration.json"
    if f.exists() and not args.force:
        print("already preregistered:", json.loads(f.read_text())["sha256"])
        return
    fp = gate.fingerprint(ROOT)
    fp["created"] = dt.datetime.now().isoformat(timespec="seconds")
    f.write_text(json.dumps(fp, indent=1, default=list))
    page = DATA / "reports" / "preregistration.html"
    rows = "".join(f"<tr><td>{k}</td><td><code>{v}</code></td></tr>" for k, v in fp["files"].items())
    page.write_text(f"<h2>All-In signals: Gate B rules frozen</h2><p>Created {fp['created']}. "
                    f"Combined SHA-256:</p><p><code>{fp['sha256']}</code></p><p>Criteria: "
                    f"<code>{json.dumps(fp['criteria'], default=list)}</code></p><table>{rows}</table>"
                    "<p>Sent before the strict Gate B ran on held-out data. Any later change to these files "
                    "changes the hash and blocks `allin gate`.</p>")
    print(fp["sha256"])
    res = mailer.send(f"All-In signals: rules frozen {fp['sha256'][:12]}", page)
    print("email:", res)
    if res.get("sent"):                      # the gate only runs once the fingerprint is timestamped outside
        fp["emailed"] = res.get("id")
        f.write_text(json.dumps(fp, indent=1, default=list))


def cmd_gate(args):
    """Strict Gate B. Refuses to run if the frozen rules changed since preregistration."""
    from . import gate
    from .config import ROOT
    f = DATA / "preregistration.json"
    if not f.exists():
        raise SystemExit("run `allin preregister` first")
    reg = json.loads(f.read_text())
    if not reg.get("emailed"):
        raise SystemExit("the fingerprint email was not confirmed sent; rerun `allin preregister --force`")
    now = gate.fingerprint(ROOT)["sha256"]
    if now != reg["sha256"]:
        raise SystemExit(f"frozen rules changed since preregistration ({reg['sha256'][:12]} -> {now[:12]})")
    res = gate.run(db.connect())
    res.update(decided=dt.date.today().isoformat(), preregistration=reg["sha256"])
    (DATA / "gate.json").write_text(json.dumps(res, indent=1, default=list))
    (DATA / "params.json").write_text(json.dumps(res["params"], indent=1))
    print(json.dumps({k: res.get(k) for k in ("n_test", "n_act", "market", "placebo", "factor", "passes", "reason")},
                     indent=1, default=list))


def cmd_monitor(args):
    """Monthly forward test + scorecard email; switches the advice mode by rule."""
    from . import mailer, monitor, portfolio
    con = db.connect()
    cmd_score(argparse.Namespace(tune=False))
    for b in ("inception", "live"):
        portfolio.run(con, b)
    e = monitor.run(con)
    print(json.dumps(e, indent=1))
    cmd_site(argparse.Namespace(publish=True, message=f"Monthly forward test {e['date']}"))
    page = DATA / "reports" / f"monitor-{e['date']}.html"
    rows = "".join(f"<tr><td>{k}</td><td>{v if not isinstance(v, float) else round(v, 4)}</td></tr>" for k, v in e.items())
    page.write_text(f"<h2>All-In signals: monthly forward test</h2><p>Mode: <b>{'trade suggestions' if e['mode_after'] else 'ideas only'}</b>"
                    f" ({e['why']}).</p><table>{rows}</table><p>Dashboard: <a href='{SITE_URL}'>{SITE_URL}</a></p>")
    print("email:", mailer.send(f"All-In signals monthly: {'trades' if e['mode_after'] else 'ideas only'} · "
                                f"{e.get('n_matured', 0)} forward calls matured", page))



def cmd_site(args):
    """Rebuild docs/ (dashboard, weekly pages, evidence) and optionally commit + push."""
    import subprocess
    from . import site
    from .config import ROOT
    docs = site.build(db.connect())
    print("built", docs)
    if args.publish:
        def git(*a):
            return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True)
        git("add", "docs")
        if git("diff", "--cached", "--quiet").returncode == 0:
            print("no site changes"); return
        print(git("commit", "-m", args.message or f"Site update {dt.date.today()}").stdout.strip())
        for attempt in range(4):
            r = git("push", "-u", "origin", "main")
            if r.returncode == 0:
                print("pushed"); return
            import time; time.sleep(2 ** (attempt + 1))
        print("push failed:", r.stderr[-300:])


def main():
    p = argparse.ArgumentParser(prog="allin")
    sub = p.add_subparsers(required=True)
    sub.add_parser("sync", help="pull the RSS feed into the database").set_defaults(fn=cmd_sync)
    t = sub.add_parser("transcribe", help="audio -> speaker-labelled transcript")
    t.add_argument("which", nargs="?", default="pilot", help="pilot | recent | all | latest | comma-separated ids")
    t.add_argument("--limit", type=int, default=10_000)
    t.set_defaults(fn=cmd_transcribe)
    x = sub.add_parser("extract", help="transcript -> calls, takeaways, quotes (Claude)")
    x.add_argument("which", nargs="?", default="pilot")
    x.add_argument("--limit", type=int, default=10_000)
    x.set_defaults(fn=cmd_extract)
    s = sub.add_parser("score", help="score calls against prices")
    s.add_argument("--tune", action="store_true", help="re-fit weights on the training window")
    s.set_defaults(fn=cmd_score)
    sub.add_parser("validate", help="Gate B: train vs held-out results").set_defaults(fn=cmd_validate)
    sub.add_parser("attention", help="Wikipedia pageviews lead/lag").set_defaults(fn=cmd_attention)
    b = sub.add_parser("portfolio", help="advance or replay a paper book")
    b.add_argument("book", choices=["live", "backtest"])
    b.set_defaults(fn=cmd_portfolio)
    sub.add_parser("report", help="build this week's HTML report").set_defaults(fn=cmd_report)
    m = sub.add_parser("email", help="build and send the report")
    m.add_argument("--force", action="store_true")
    m.set_defaults(fn=cmd_email)
    sub.add_parser("weekly", help="the full Saturday run").set_defaults(fn=cmd_weekly)
    pr = sub.add_parser("preregister", help="freeze and email the Gate B rules fingerprint")
    pr.add_argument("--force", action="store_true")
    pr.set_defaults(fn=cmd_preregister)
    sub.add_parser("gate", help="strict Gate B (placebo, factor-adjusted, purged)").set_defaults(fn=cmd_gate)
    sub.add_parser("monitor", help="monthly forward test, mode switch, scorecard").set_defaults(fn=cmd_monitor)
    si = sub.add_parser("site", help="rebuild the GitHub Pages site in docs/")
    si.add_argument("--publish", action="store_true", help="commit and push docs/")
    si.add_argument("--message")
    si.set_defaults(fn=cmd_site)
    al = sub.add_parser("alert", help="on release: process new weekly episodes and send the alert")
    al.add_argument("--days", type=int, default=4, help="only episodes published in the last N days")
    al.set_defaults(fn=cmd_alert)
    args = p.parse_args()
    args.fn(args)
