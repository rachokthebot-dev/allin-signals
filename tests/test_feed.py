from allin_signals.feed import _minutes, rule


def test_numbered_episodes_are_weekly():
    assert rule("E174: Inflation stays hot, AI disclosure bill", 87) is True


def test_numbered_interviews_go_to_claude():
    assert rule("E155: In conversation with Tucker Carlson, plus OpenAI chaos", 129) is None


def test_specials_are_not_weekly():
    assert rule("#AIS: Palmer Luckey on Anduril", 61) is False
    assert rule("Howard Lutnick | All-In DC", 104) is False
    assert rule("JD Vance | All-In Summit 2024", 46) is False


def test_short_episodes_are_not_weekly():
    assert rule("CrowdStrike CEO: AI Cyberattack Wave", 53) is False


def test_unnumbered_long_titles_go_to_claude():
    assert rule("CoreWeave Crash, AI Trade Cracks, Anthropic IPO Red Flags", 94) is None


def test_minutes():
    assert _minutes("01:16:41") == 76 + 41 / 60
    assert _minutes("53:28") == 53 + 28 / 60
