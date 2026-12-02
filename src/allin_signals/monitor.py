"""Monthly forward test: is the frozen scoring still earning its keep on calls it never saw?

Forward set = Act-tier calls made after the rules were frozen (preregistration date), once matured.
- >= 25 forward Act calls and all three strict tests pass  -> mode "trades"
- >= 10 forward Act calls and mean excess below the placebo median -> mode "ideas" (downgrade)
- otherwise the last mode stands (still accumulating evidence)
Every run appends to data/monitor-history.json; the current mode lives in data/gate.json.
"""
import datetime as dt
import json

import numpy as np

from . import gate, market, score
from .config import DATA

MIN_UPGRADE, MIN_DOWNGRADE = 25, 10


def forward_act(con, frozen_on: str, params: score.Params, cut: float):
    full = [dict(r) for r in score.primary(con)]
    gate.with_returns(con, full)
    sc = score.ex_ante(full, params)
    return [r for r in full if r["published"] >= frozen_on and r["id"] in sc and sc[r["id"]] >= cut], full


def evaluate(con, act, rng):
    px = market.Prices(con)
    matured = [r for r in act if r["matured"]]
    out = {"n_act": len(act), "n_matured": len(matured)}
    if not matured:
        return out
    ex = [gate.ann_excess(r) for r in matured]
    months = [r["published"][:7] for r in matured]
    plac = gate.placebo(matured, rng)
    adj = [(gate.factor_adjusted(px, r), r["published"][:7]) for r in matured]
    adj = [(a, m) for a, m in adj if a is not None]
    out.update({
        "mean_excess": float(np.mean(ex)), "hit": float(np.mean([r["excess"] > 0 for r in matured])),
        "market_p": gate.month_bootstrap_p(ex, months, rng),
        "placebo_median": float(np.median(plac)), "placebo_p95": float(np.percentile(plac, 95)),
        "factor_alpha": float(np.mean([a for a, _ in adj])) if adj else None,
        "factor_p": gate.month_bootstrap_p([a for a, _ in adj], [m for _, m in adj], rng) if adj else 1.0})
    return out


def decide(stats: dict, current: bool) -> tuple[bool, str]:
    n = stats.get("n_matured", 0)
    if n >= MIN_UPGRADE:
        ok = (stats["mean_excess"] > gate.BAR_EXCESS and stats["hit"] > gate.BAR_HIT and stats["market_p"] < gate.ALPHA
              and stats["mean_excess"] > stats["placebo_p95"]
              and (stats["factor_alpha"] or 0) > 0 and stats["factor_p"] < gate.ALPHA)
        return ok, ("forward test passed all three checks" if ok else "forward test did not pass all three checks")
    if n >= MIN_DOWNGRADE and stats["mean_excess"] < stats["placebo_median"]:
        return False, "forward Act calls trail the placebo median"
    return current, f"accumulating forward evidence ({n} matured Act calls; upgrade review at {MIN_UPGRADE})"


def run(con) -> dict:
    g = json.loads((DATA / "gate.json").read_text())
    reg = json.loads((DATA / "preregistration.json").read_text())
    frozen_on = reg["created"][:10]
    params = score.Params(**g["params"])
    act, _ = forward_act(con, frozen_on, params, g["act_cut"])
    stats = evaluate(con, act, np.random.default_rng(gate.SEED))
    mode, why = decide(stats, bool(g.get("passes")))
    entry = {"date": dt.date.today().isoformat(), "frozen_on": frozen_on, "mode_before": bool(g.get("passes")),
             "mode_after": mode, "why": why, **stats}
    hist_f = DATA / "monitor-history.json"
    hist = json.loads(hist_f.read_text()) if hist_f.exists() else []
    hist.append(entry)
    hist_f.write_text(json.dumps(hist, indent=1))
    if mode != bool(g.get("passes")):
        g.update(passes=mode, mode_changed=entry["date"], mode_reason=why)
        (DATA / "gate.json").write_text(json.dumps(g, indent=1, default=list))
    return entry
