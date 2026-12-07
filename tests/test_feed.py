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


def test_fallback_weekly_when_claude_is_unavailable():
    from allin_signals.feed import fallback_weekly
    assert fallback_weekly({"title": "Jensen Grilled, Nvidia Under Fire, Encryption Panic",
                            "published": "2026-12-05", "duration_min": 88}) is True
    assert fallback_weekly({"title": "Eric Weinstein: The State of American Science",
                            "published": "2026-12-05", "duration_min": 90}) is False
    assert fallback_weekly({"title": "Topic list", "published": "2026-12-01", "duration_min": 90}) is False  # Tuesday


def test_imessage_timeout_is_not_fatal(monkeypatch, tmp_path):
    import subprocess
    from allin_signals import mailer
    (tmp_path / "local.yaml").write_text('imessage_to: "+10000000000"\n')
    monkeypatch.setattr(mailer, "CONFIG", tmp_path)
    def hang(*a, **k):
        raise subprocess.TimeoutExpired(cmd="osascript", timeout=60)
    monkeypatch.setattr(mailer.subprocess, "run", hang)
    assert mailer.imessage("hi") is False
