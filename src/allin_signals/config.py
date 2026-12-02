import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
AUDIO = DATA / "audio"
TRANSCRIPTS = DATA / "transcripts"
DB_PATH = Path(os.environ.get("ALLIN_DB", DATA / "allin.db"))
CONFIG = ROOT / "config"

FEED_URL = "https://allinchamathjason.libsyn.com/rss"
HOSTS = ["Chamath Palihapitiya", "Jason Calacanis", "David Sacks", "David Friedberg"]

BENCHMARK = "SPY"
EXCLUDED_TICKERS = {"AAPL"}  # day-job constraint

# Scope: the last ~3 years of weekly shows (user decision 2026-11-29).
ANALYSIS_START = "2023-12-01"
# Weights are tuned on calls up to TRAIN_END; calls after it are held out for validation.
TRAIN_END = "2024-12-31"

EXTRACT_MODEL = "sonnet"


def themes() -> dict:
    """Frozen theme -> instrument map. Edit only before the backtest, never after."""
    return yaml.safe_load((CONFIG / "themes.yaml").read_text())["themes"]
