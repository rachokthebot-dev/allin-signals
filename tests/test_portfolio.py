import datetime as dt
import json

import pandas as pd
import pytest

from allin_signals import portfolio
from test_score import FakePrices, add_claim, mem_db, series


def test_position_sizing_caps_and_skips_aapl(monkeypatch):
    con = mem_db()
    px = FakePrices({"IGV": series("2023-01-02", "2026-12-31", 100, 120),
                     "SMH": series("2023-01-02", "2026-12-31", 100, 120),
                     "AAPL": series("2023-01-02", "2026-12-31", 100, 120),
                     "SPY": series("2023-01-02", "2026-12-31", 100, 110)})
    monkeypatch.setattr(portfolio.market, "Prices", lambda con: px)
    monkeypatch.setattr(portfolio, "threshold", lambda con: 1.0)
    add_claim(con, "e1", "2025-02-07", "software_saas")
    add_claim(con, "e1", "2025-02-07", None, tickers=["AAPL"])
    add_claim(con, "e1", "2025-02-07", "semiconductors", direction="short")
    con.execute("UPDATE episodes SET status='extracted'")
    con.execute("UPDATE claims SET ex_ante=5.0")                # far above threshold
    con.execute("UPDATE claims SET specificity='ticker' WHERE tickers LIKE '%AAPL%'")
    portfolio.run(con, "backtest", today=dt.date(2026, 6, 1))
    ps = {(p["instrument"], p["side"]): p for p in con.execute("SELECT * FROM positions")}
    assert ("AAPL", "long") not in ps
    assert ps[("IGV", "long")]["weight"] == 0.10
    assert ps[("SMH", "short")]["weight"] == 0.05
    assert ps[("IGV", "long")]["entry_date"] == "2025-02-10"   # Monday after
    assert ps[("IGV", "long")]["exit_due"] == "2025-08-10"     # 6-month default hold
    assert ps[("IGV", "long")]["exit_date"] is not None


def test_nav_tracks_weighted_return(monkeypatch):
    con = mem_db()
    px = FakePrices({"IGV": series("2023-01-02", "2026-12-31", 100, 100),
                     "SPY": series("2023-01-02", "2026-12-31", 100, 100)})
    px.by["IGV"].loc[pd.Timestamp("2025-03-03"):, ["open", "close"]] = 150.0
    monkeypatch.setattr(portfolio.market, "Prices", lambda con: px)
    add_claim(con, "e1", "2025-02-07", "software_saas")
    con.execute("INSERT INTO positions (book,claim_id,instrument,side,weight,entry_date,entry_px,exit_due)"
                " VALUES ('backtest',1,'IGV','long',0.1,'2025-02-10',100,'2025-08-10')")
    n = portfolio.nav(con, "backtest", today=dt.date(2025, 4, 1))
    assert n["nav"].iloc[-1] == pytest.approx(1.05)            # 10% weight x +50%
    assert n["nav"].iloc[0] == pytest.approx(1.0)


def test_trade_suggestions_only_after_gate_passes(tmp_path, monkeypatch):
    from allin_signals import report
    monkeypatch.setattr(report, "DATA", tmp_path)
    assert report.gate_passes() is False                     # never validated -> ideas only
    (tmp_path / "gate.json").write_text('{"passes": false}')
    assert report.gate_passes() is False
    (tmp_path / "gate.json").write_text('{"passes": true}')
    assert report.gate_passes() is True


def _book(monkeypatch, igv):
    con = mem_db()
    px = FakePrices({"IGV": igv, "SPY": series("2023-01-02", "2026-12-31", 100, 110)})
    monkeypatch.setattr(portfolio.market, "Prices", lambda con: px)
    monkeypatch.setattr(portfolio, "threshold", lambda con: 1.0)
    return con


def _opened_igv_long(con):
    add_claim(con, "e1", "2025-02-07", "software_saas")                       # Sacks, long
    con.execute("UPDATE episodes SET status='extracted'")
    con.execute("UPDATE claims SET ex_ante=5.0")


def test_same_speaker_reversal_closes_at_next_monday_open(monkeypatch):
    con = _book(monkeypatch, series("2023-01-02", "2026-12-31", 100, 101, 0.003))
    _opened_igv_long(con)
    add_claim(con, "e2", "2025-03-07", "software_saas", direction="short")    # Sacks flips
    con.execute("UPDATE episodes SET status='extracted'")
    con.execute("UPDATE claims SET ex_ante=0.1 WHERE episode_id='e2'")       # below the bar, but same speaker
    portfolio.run(con, "backtest", today=dt.date(2025, 6, 1))
    p = con.execute("SELECT * FROM positions WHERE claim_id=1").fetchone()
    assert p["exit_date"] == "2025-03-10" and p["exit_reason"].startswith("reversed: David Sacks")


def test_other_speaker_needs_to_clear_the_bar_to_reverse(monkeypatch):
    con = _book(monkeypatch, series("2023-01-02", "2026-12-31", 100, 101, 0.003))
    _opened_igv_long(con)
    add_claim(con, "e2", "2025-03-07", "software_saas", direction="short", speaker="Jason Calacanis")
    con.execute("UPDATE episodes SET status='extracted'")
    con.execute("UPDATE claims SET ex_ante=0.1 WHERE episode_id='e2'")
    portfolio.run(con, "backtest", today=dt.date(2025, 6, 1))
    assert con.execute("SELECT exit_date FROM positions WHERE claim_id=1").fetchone()[0] is None


def test_reaffirmation_extends_the_exit(monkeypatch):
    con = _book(monkeypatch, series("2023-01-02", "2026-12-31", 100, 101, 0.003))
    _opened_igv_long(con)
    add_claim(con, "e2", "2025-05-02", "software_saas")                       # Sacks repeats
    con.execute("UPDATE episodes SET status='extracted'")
    con.execute("UPDATE claims SET first_claim_id=1 WHERE episode_id='e2'")
    portfolio.run(con, "backtest", today=dt.date(2025, 6, 1))
    p = con.execute("SELECT * FROM positions WHERE claim_id=1").fetchone()
    assert p["exit_due"] == "2025-11-05" and "extended 2025-05-02" in p["note"]


def test_stop_closes_on_a_big_adverse_move(monkeypatch):
    igv = series("2023-01-02", "2026-12-31", 100, 101, 0.003)
    igv.loc[pd.Timestamp("2025-03-03"):, ["open", "close"]] = 70.0            # -30% gap
    con = _book(monkeypatch, igv)
    _opened_igv_long(con)
    portfolio.run(con, "backtest", today=dt.date(2025, 6, 1))
    p = con.execute("SELECT * FROM positions WHERE claim_id=1").fetchone()
    assert p["exit_date"] == "2025-03-03" and p["exit_reason"].startswith("stop")


def test_weekly_page_logs_open_and_close_and_escapes_text(monkeypatch):
    from allin_signals import site
    con = _book(monkeypatch, series("2023-01-02", "2026-12-31", 100, 101, 0.003))
    _opened_igv_long(con)
    con.execute("UPDATE claims SET claim='<script>x</script>', quote='q'")
    monkeypatch.setitem(portfolio.BOOK_STARTS, "inception", "2025-01-01")
    monkeypatch.setattr(site, "BOOKS", ("inception",))
    portfolio.run(con, "inception", today=dt.date(2025, 6, 1))
    ep = con.execute("SELECT * FROM episodes").fetchone()
    html = site.weekly_page(con, ep, None, None, (0.5, 1.0), portfolio.market.Prices(con), None)
    assert "Opened" in html and "IGV" in html and "<script>x" not in html and "&lt;script&gt;" in html


def test_opposite_calls_same_week_take_only_the_higher_score(monkeypatch):
    con = _book(monkeypatch, series("2023-01-02", "2026-12-31", 100, 101, 0.003))
    add_claim(con, "e1", "2025-02-07", "software_saas")                                  # long, score 5
    add_claim(con, "e1", "2025-02-07", "software_saas", direction="short", speaker="Jason Calacanis")
    con.execute("UPDATE episodes SET status='extracted'")
    con.execute("UPDATE claims SET ex_ante=CASE direction WHEN 'long' THEN 5.0 ELSE 3.0 END")
    portfolio.run(con, "backtest", today=dt.date(2025, 6, 1))
    sides = [r[0] for r in con.execute("SELECT side FROM positions")]
    assert sides == ["long"]
    assert "conflicts" in con.execute("SELECT reason FROM skips").fetchone()[0]


def test_book_full_is_recorded(monkeypatch):
    con = _book(monkeypatch, series("2023-01-02", "2026-12-31", 100, 101, 0.003))
    monkeypatch.setattr(portfolio, "MAX_OPEN", 0)
    _opened_igv_long(con)
    portfolio.run(con, "backtest", today=dt.date(2025, 6, 1))
    assert con.execute("SELECT reason FROM skips").fetchone()[0].startswith("book full")


def test_tilt_book_equals_spy_when_the_call_just_tracks_spy(monkeypatch):
    con = mem_db()
    px = FakePrices({"IGV": series("2023-01-02", "2026-12-31", 100, 150),
                     "SPY": series("2023-01-02", "2026-12-31", 100, 150)})
    monkeypatch.setattr(portfolio.market, "Prices", lambda con: px)
    add_claim(con, "e1", "2025-02-07", "software_saas")
    entry_px = float(px.by["IGV"].loc["2025-02-10", "open"])
    con.execute("INSERT INTO positions (book,claim_id,instrument,side,weight,entry_date,entry_px,exit_due)"
                f" VALUES ('backtest',1,'IGV','long',0.1,'2025-02-10',{entry_px},'2026-08-10')")
    n = portfolio.nav(con, "backtest", today=dt.date(2026, 1, 1))
    assert n["nav"].iloc[-1] == pytest.approx(n["spy"].iloc[-1], abs=1e-6)     # no edge -> exactly SPY
    assert n["standalone"].iloc[-1] < n["spy"].iloc[-1]                        # 10% invested lags SPY


def test_allocation_nets_to_100_percent():
    P = lambda i, w, side, bench="SPY": {"instrument": i, "weight": w, "side": side, "bench": bench}
    a = portfolio.allocation([P("IGV", 0.10, "long"), P("QQQ", 0.05, "long"), P("TLT", 0.05, "short")])
    assert a["spy"] == pytest.approx(0.90)                       # 100 - 15 long + 5 short
    assert a["net"] == pytest.approx(1.0)
    assert [r["holding"] for r in a["rows"]] == ["SPY (core)", "IGV", "QQQ", "TLT"]
    assert portfolio.allocation([])["spy"] == 1.0


def test_cash_benchmark_calls_change_total_exposure():
    P = lambda i, w, side, bench: {"instrument": i, "weight": w, "side": side, "bench": bench}
    bull = portfolio.allocation([P("SPY", 0.08, "long", "CASH")])
    assert bull["spy"] == pytest.approx(1.08) and len(bull["rows"]) == 1      # merged into the core
    bear = portfolio.allocation([P("SPY", 0.05, "short", "CASH")])
    assert bear["spy"] == pytest.approx(0.95) and bear["net"] == pytest.approx(0.95)
    rates = portfolio.allocation([P("TLT", 0.05, "long", "CASH")])
    assert rates["spy"] == pytest.approx(1.0) and rates["net"] == pytest.approx(1.05)


def test_cash_benchmark_position_counts_its_absolute_return(monkeypatch):
    con = mem_db()
    px = FakePrices({"SPY": series("2023-01-02", "2026-12-31", 100, 150)})
    monkeypatch.setattr(portfolio.market, "Prices", lambda con: px)
    add_claim(con, "e1", "2025-02-07", "broad_us_market")
    e0 = float(px.by["SPY"].loc["2025-02-10", "open"])
    con.execute("INSERT INTO positions (book,claim_id,instrument,side,weight,entry_date,entry_px,exit_due,bench)"
                f" VALUES ('backtest',1,'SPY','long',0.1,'2025-02-10',{e0},'2026-08-10','CASH')")
    n = portfolio.nav(con, "backtest", today=dt.date(2026, 1, 1))
    gain = float(px.by["SPY"].loc[:"2026-01-01", "close"].iloc[-1]) / e0 - 1
    assert n["nav"].iloc[-1] - n["spy"].iloc[-1] == pytest.approx(0.1 * gain, abs=1e-6)   # 110% in SPY
