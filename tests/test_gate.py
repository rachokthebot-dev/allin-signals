import numpy as np
import pandas as pd
import pytest

from allin_signals import gate
from test_score import FakePrices, series


def r(ret, bench, direction="long", entry="2025-01-06", exit_="2026-01-05"):
    s = 1 if direction == "long" else -1
    return {"ret": ret, "bench_ret": bench, "direction": direction, "entry_date": entry, "exit_date": exit_,
            "excess": s * (ret - bench), "instrument": "X"}


def test_month_bootstrap_rejects_a_clear_positive_mean_and_keeps_zero():
    rng = np.random.default_rng(0)
    months = [f"2025-{m:02d}" for m in range(1, 13) for _ in range(3)]
    assert gate.month_bootstrap_p([0.2] * 36, months, rng, n=500) == 0.0
    noisy = list(np.random.default_rng(1).normal(0, 0.3, 36))
    assert gate.month_bootstrap_p(noisy, months, rng, n=500) > 0.05


def test_month_bootstrap_needs_several_months():
    assert gate.month_bootstrap_p([1.0, 1.0], ["2025-01", "2025-01"], np.random.default_rng(0)) == 1.0


def test_placebo_is_centered_and_a_perfect_picker_beats_it():
    rows = [r(0.3, 0.1)] * 10 + [r(-0.1, 0.1, "short")] * 10      # every call right
    plac = gate.placebo(rows, np.random.default_rng(0), n=400)
    real = np.mean([gate.ann_excess(x) for x in rows])
    assert abs(np.median(plac)) < 0.1 and real > np.percentile(plac, 95)


def test_factor_adjustment_removes_pure_beta():
    idx = pd.bdate_range("2024-01-01", "2026-03-31")
    f = pd.Series(100 * np.exp(np.cumsum(np.random.default_rng(3).normal(0.0005, 0.01, len(idx)))), index=idx)
    df = lambda s: pd.DataFrame({"open": s, "close": s})
    px = FakePrices({"X": df(f), "QQQ": df(f), "SMH": df(f * 0 + 100 + np.arange(len(idx)) * 0.001),
                     "MTUM": df(f * 0 + 100 + np.arange(len(idx)) * 0.002)})
    a = gate.factor_adjusted(px, r(0, 0))                       # X is QQQ: no skill left
    assert a == pytest.approx(0, abs=0.02)


def test_tune_marked_only_uses_calls_with_three_months_of_marks():
    from allin_signals import score
    rows = []
    for i in range(40):
        good = i % 2 == 0
        rows.append({"id": i, "published": f"2024-0{1 + i % 6}-05", "speaker": "David Sacks", "theme": "software_saas",
                     "matured": 0, "exit_date": "2025-01-01", "entry_date": "2024-07-01" if i < 30 else "2024-12-01",
                     "excess": 0.2 if good else -0.2, "z": 0.0, "contrarian": 1.5 if good else 1.0,
                     "conviction": 2, "specificity": "sector", "reaction": "none", "has_stake": 0})
    p, info = gate.tune_marked(rows)
    assert info["n_usable"] == 30                              # Dec entries have < 3 months of marks
    assert p.use_contrarian is True                            # contrarian calls were the winners here


def test_primary_rows_get_the_returns_the_placebo_needs():
    from test_score import add_claim, mem_db
    con = mem_db()
    add_claim(con, "a", "2025-02-07", "software_saas")
    con.execute("INSERT INTO scores (claim_id,instrument,kind,entry_date,exit_date,ret,bench_ret,excess,z,score,"
                "contrarian,matured) VALUES (1,'IGV','etf','2025-02-10','2026-02-09',0.3,0.1,0.2,1,1,1,1)")
    from allin_signals import score
    rows = gate.with_returns(con, [dict(r) for r in score.primary(con)])
    assert rows[0]["ret"] == 0.3 and rows[0]["bench_ret"] == 0.1
    gate.placebo(rows, np.random.default_rng(0), n=10)       # no KeyError


def test_monitor_holds_mode_while_accumulating():
    from allin_signals import monitor
    assert monitor.decide({"n_matured": 3}, False) == (False, monitor.decide({"n_matured": 3}, False)[1])
    assert monitor.decide({"n_matured": 3}, True)[0] is True


def test_monitor_downgrades_when_forward_calls_trail_placebo():
    from allin_signals import monitor
    s = {"n_matured": 12, "mean_excess": -0.05, "placebo_median": 0.0}
    assert monitor.decide(s, True)[0] is False


def test_monitor_upgrades_only_when_all_three_pass():
    from allin_signals import monitor
    good = {"n_matured": 30, "mean_excess": 0.2, "hit": 0.7, "market_p": 0.01, "placebo_p95": 0.1,
            "placebo_median": 0.0, "factor_alpha": 0.15, "factor_p": 0.02}
    assert monitor.decide(good, False)[0] is True
    assert monitor.decide({**good, "factor_p": 0.2}, False)[0] is False
    assert monitor.decide({**good, "mean_excess": 0.08}, False)[0] is False      # below placebo p95
