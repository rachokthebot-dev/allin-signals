import datetime as dt

import pandas as pd

from allin_signals.attention import lead_ratio, quiet


def views(before, after, day="2024-06-01"):
    d = pd.Timestamp(day)
    idx = pd.date_range(d - pd.Timedelta(days=400), d + pd.Timedelta(days=120))
    return pd.Series([before if i <= d else after for i in idx], index=idx)


def test_attention_rising_after_episode_gives_high_ratio():
    assert lead_ratio(views(100, 300), dt.date(2024, 6, 1)) == 3.0


def test_flat_attention_ratio_is_one():
    assert lead_ratio(views(100, 100), dt.date(2024, 6, 1)) == 1.0


def test_window_not_passed_yet_returns_none():
    v = views(100, 300)
    assert lead_ratio(v, dt.date(2024, 9, 1)) is None


def test_quiet_when_views_at_norm():
    assert quiet(views(100, 100), dt.date(2024, 6, 1)) is True
