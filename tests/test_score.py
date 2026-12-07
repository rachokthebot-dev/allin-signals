import datetime as dt
import json
import sqlite3

import numpy as np
import pandas as pd
import pytest

from allin_signals import db, market, score


def series(start, end, start_px, end_px, wiggle=0.0, seed=0):
    """Business-day prices moving geometrically from start_px to end_px (+ optional noise)."""
    idx = pd.bdate_range(start, end)
    px = start_px * (end_px / start_px) ** np.linspace(0, 1, len(idx))
    if wiggle:
        px = px * (1 + np.random.default_rng(seed).normal(0, wiggle, len(idx)))
    return pd.DataFrame({"open": px, "close": px}, index=idx)


class FakePrices(market.Prices):
    def __init__(self, by):
        self.by = by


def test_entry_is_monday_after_episode():
    assert market.entry_date("2026-02-27") == dt.date(2026, 3, 2)   # Fri -> Mon
    assert market.entry_date("2026-02-28") == dt.date(2026, 3, 2)   # Sat -> Mon
    assert market.entry_date("2026-03-02") == dt.date(2026, 3, 9)   # Mon -> next Mon


def two_legs(pre_end, post_end, bench_post_end=110.0):
    """Instrument flat at 100 for a year, falls to pre_end by the episode, then to post_end.
    SPY flat at 100, then rises to bench_post_end."""
    ep = "2024-01-05"
    inst = pd.concat([series("2023-01-02", "2023-10-05", 100, 100, 0.01),
                      series("2023-10-06", "2024-01-08", 100, pre_end),
                      series("2024-01-09", "2025-01-08", pre_end, post_end)])
    spy = pd.concat([series("2023-01-02", "2024-01-08", 100, 100),
                     series("2024-01-09", "2025-01-08", 100, bench_post_end)])
    return ep, FakePrices({"X": inst, "SPY": spy})


def test_long_call_excess_return_vs_spy():
    ep, px = two_legs(pre_end=70, post_end=84)        # +20% after the call; SPY +10%
    m = score.measure(px, "X", "SPY", ep, 12, "long", dt.date(2026, 1, 1))
    assert m["matured"] == 1
    assert m["ret"] == pytest.approx(0.20, abs=0.01)
    assert m["excess"] == pytest.approx(0.10, abs=0.015)


def test_buying_after_a_30pct_drop_gets_full_contrarian_bonus():
    ep, px = two_legs(pre_end=70, post_end=84)
    m = score.measure(px, "X", "SPY", ep, 12, "long", dt.date(2026, 1, 1))
    assert m["contrarian"] == pytest.approx(2.0, abs=0.05)


def test_shorting_after_a_drop_is_not_contrarian_and_pays_borrow():
    ep, px = two_legs(pre_end=70, post_end=84)
    m = score.measure(px, "X", "SPY", ep, 12, "short", dt.date(2026, 1, 1))
    assert m["contrarian"] == pytest.approx(1.0)
    assert m["excess"] == pytest.approx(-0.10 - 0.01, abs=0.015)


def test_cash_benchmark_uses_absolute_return():
    ep, px = two_legs(pre_end=100, post_end=105)
    m = score.measure(px, "X", "CASH", ep, 12, "long", dt.date(2026, 1, 1))
    assert m["bench_ret"] == 0.0
    assert m["excess"] == pytest.approx(0.05, abs=0.01)


def test_unmatured_call_marks_to_today():
    ep, px = two_legs(pre_end=70, post_end=84)
    m = score.measure(px, "X", "SPY", ep, 12, "long", dt.date(2024, 7, 1))
    assert m["matured"] == 0
    assert m["exit_date"] <= "2024-07-01"


def mem_db():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(db.SCHEMA)
    return con


def add_claim(con, ep_id, published, theme, direction="long", tickers=(), speaker="David Sacks"):
    con.execute("INSERT OR IGNORE INTO episodes (id,title,published,is_weekly) VALUES (?,?,?,1)",
                (ep_id, ep_id, published))
    con.execute("INSERT INTO claims (episode_id,speaker,ts,quote,claim,signal_type,theme,tickers,"
                "direction,horizon_months,conviction,specificity,has_stake,reaction) "
                "VALUES (?,?,?,?,?,?,?,?,?,12,2,'sector',0,'none')",
                (ep_id, speaker, 0, "q", "c", "thesis", theme, json.dumps(list(tickers)),
                 direction))


def test_repeat_within_six_months_points_to_first_mention():
    con = mem_db()
    add_claim(con, "a", "2024-01-05", "software_saas")
    add_claim(con, "b", "2024-03-01", "software_saas")              # repeat
    add_claim(con, "c", "2024-03-01", "software_saas", "short")     # different direction
    add_claim(con, "d", "2025-06-01", "software_saas")              # > 6 months later: new
    score.dedupe(con)
    first = dict(con.execute("SELECT episode_id || direction, first_claim_id FROM claims"))
    assert first["along"] is None
    assert first["blong"] == 1
    assert first["cshort"] is None
    assert first["dlong"] is None


def row(id, published, exit_date, z, matured=1, speaker="David Sacks", theme="software_saas"):
    return {"id": id, "published": published, "exit_date": exit_date, "z": z, "matured": matured,
            "speaker": speaker, "theme": theme, "contrarian": 1.0, "conviction": 2,
            "specificity": "sector", "reaction": "none", "has_stake": 0}


def test_ex_ante_only_uses_calls_that_matured_before():
    rows = [row(1, "2021-01-01", "2022-01-01", z=2.0),
            row(2, "2021-06-01", "2022-06-01", z=2.0),    # call 2 made before call 1 matured
            row(3, "2022-02-01", "2023-02-01", z=0.0)]    # call 3 made after call 1 matured
    p = score.Params(base=0.0, shrink=0.0)
    s = score.ex_ante(rows, p)
    assert s[1] == 0 and s[2] == 0                       # no record yet
    assert s[3] == pytest.approx(2.0)                    # sees call 1 only


def test_track_record_is_per_speaker_and_category():
    rows = [row(1, "2021-01-01", "2022-01-01", z=3.0, speaker="David Sacks"),
            row(2, "2023-01-01", "2024-01-01", z=0.0, speaker="Jason Calacanis"),
            row(3, "2023-01-01", "2024-01-01", z=0.0, speaker="David Sacks", theme="bitcoin")]
    s = score.ex_ante(rows, score.Params(base=0.0, shrink=0.0))
    assert s[2] == 0 and s[3] == 0


def test_same_view_from_another_speaker_is_not_a_repeat():
    con = mem_db()
    add_claim(con, "a", "2024-01-05", "software_saas")
    add_claim(con, "b", "2024-02-01", "software_saas", speaker="Chamath Palihapitiya")
    score.dedupe(con)
    assert [r[0] for r in con.execute("SELECT first_claim_id FROM claims")] == [None, None]


def test_two_guests_are_not_repeats_of_each_other():
    con = mem_db()
    add_claim(con, "a", "2024-01-05", "software_saas", speaker="Brad Gerstner")
    add_claim(con, "b", "2024-02-01", "software_saas", speaker="Marc Benioff")
    score.dedupe(con)
    assert [r[0] for r in con.execute("SELECT first_claim_id FROM claims")] == [None, None]


def test_reextracting_an_episode_replaces_scored_claims():
    from allin_signals import extract
    con = mem_db()
    add_claim(con, "a", "2024-01-05", "software_saas")
    con.execute("INSERT INTO scores (claim_id,instrument,kind,matured) VALUES (1,'IGV','etf',0)")
    extract.store(con, "a", {"speakers": [], "claims": [], "takeaways": [], "quotes": [], "attention": []})
    assert con.execute("SELECT count(*) FROM claims").fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM scores").fetchone()[0] == 0


def test_ticker_equal_to_theme_etf_is_scored_once():
    claim = {"theme": "broad_us_market", "tickers": json.dumps(["SPY", "QQQ", "QQQ"])}
    insts = [i[0] for i in score.instruments(claim)]
    assert insts.count("SPY") == 1 and insts.count("QQQ") == 1


def test_ex_ante_explanation_multiplies_back_to_the_score():
    rows = [row(1, "2021-01-01", "2022-01-01", z=2.0), row(2, "2022-06-01", "2023-06-01", z=0.0)]
    why = {}
    s = score.ex_ante(rows, score.Params(base=0.25, shrink=5.0), why)
    w = why[2]
    assert w["record_n"] == 1 and w["track"] == pytest.approx(2.0 / 6, abs=1e-3)
    recomputed = (w["base"] + w["track"]) * w["contrarian"] * w["conviction_w"] * w["specificity_w"] \
        * w["reaction_w"] * w["stake_w"]
    assert recomputed == pytest.approx(s[2], rel=1e-3)


def test_call_without_an_entry_price_yet_still_gets_pre_call_features():
    _, px = two_legs(pre_end=70, post_end=84)                       # 30% drop into early Jan 2024
    trimmed = FakePrices({k: v[v.index <= "2024-01-05"] for k, v in px.by.items()})   # Friday; no Monday yet
    m = score.measure(trimmed, "X", "SPY", "2024-01-05", 12, "long", dt.date(2024, 1, 6))
    assert m is not None and m["excess"] is None and m["matured"] == 0
    assert m["contrarian"] > 1.5                                    # bought after a big drop: contrarian
