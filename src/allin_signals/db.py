import sqlite3

from .config import DATA, DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS episodes (
    id TEXT PRIMARY KEY,           -- RSS guid
    title TEXT NOT NULL,
    published TEXT NOT NULL,       -- YYYY-MM-DD
    duration_min REAL,
    audio_url TEXT,
    is_weekly INTEGER,             -- NULL until classified
    status TEXT NOT NULL DEFAULT 'new'  -- new | transcribed | extracted | failed
);
CREATE TABLE IF NOT EXISTS segments (
    episode_id TEXT NOT NULL REFERENCES episodes(id),
    start REAL NOT NULL,
    end REAL NOT NULL,
    speaker TEXT NOT NULL,         -- SPEAKER_00 until named
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS seg_ep ON segments(episode_id);
CREATE TABLE IF NOT EXISTS speaker_names (
    episode_id TEXT NOT NULL,
    label TEXT NOT NULL,
    name TEXT NOT NULL,
    PRIMARY KEY (episode_id, label)
);
CREATE TABLE IF NOT EXISTS claims (
    id INTEGER PRIMARY KEY,
    episode_id TEXT NOT NULL REFERENCES episodes(id),
    speaker TEXT NOT NULL,
    ts REAL,                       -- seconds into episode
    quote TEXT NOT NULL,
    claim TEXT NOT NULL,
    signal_type TEXT NOT NULL,     -- explicit | thesis | overreaction
    theme TEXT,                    -- key into config/themes.yaml, or NULL
    tickers TEXT NOT NULL,         -- JSON list, only tickers named in the episode
    direction TEXT NOT NULL,       -- long | short
    horizon_months INTEGER NOT NULL,
    conviction INTEGER NOT NULL,   -- 1..3
    specificity TEXT NOT NULL,     -- theme | sector | ticker
    has_stake INTEGER NOT NULL,
    reaction TEXT NOT NULL,        -- agree | mixed | disagree | none (other speakers)
    first_claim_id INTEGER,        -- set when this repeats an earlier thesis
    ex_ante REAL,                  -- predicted-on-the-day score (score.py)
    ex_ante_why TEXT               -- JSON breakdown of that score
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY,
    episode_id TEXT NOT NULL REFERENCES episodes(id),
    kind TEXT NOT NULL,            -- takeaway | quote | attention
    speaker TEXT,
    ts REAL,
    text TEXT NOT NULL,
    themes TEXT NOT NULL,          -- JSON list
    wiki TEXT                      -- attention only: Wikipedia article for pageviews
);
CREATE TABLE IF NOT EXISTS prices (
    ticker TEXT NOT NULL,
    date TEXT NOT NULL,
    open REAL,
    close REAL,
    PRIMARY KEY (ticker, date)
);
CREATE TABLE IF NOT EXISTS scores (
    claim_id INTEGER NOT NULL REFERENCES claims(id),
    instrument TEXT NOT NULL,
    kind TEXT NOT NULL,            -- etf | ticker
    entry_date TEXT, exit_date TEXT,
    ret REAL, bench_ret REAL, excess REAL,
    trailing_3m REAL, drawdown REAL,
    contrarian REAL, lead REAL, z REAL, score REAL,
    matured INTEGER NOT NULL,
    PRIMARY KEY (claim_id, instrument)
);
CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY,
    book TEXT NOT NULL,            -- backtest | live
    claim_id INTEGER NOT NULL REFERENCES claims(id),
    instrument TEXT NOT NULL,
    side TEXT NOT NULL,            -- long | short
    weight REAL NOT NULL,          -- fraction of starting capital
    entry_date TEXT NOT NULL,      -- Monday after the episode
    entry_px REAL,                 -- filled once that open is known
    exit_due TEXT NOT NULL,
    exit_date TEXT, exit_px REAL,
    exit_reason TEXT,              -- due | reversed: ... | stop: ...
    bench TEXT,                    -- SPY (a tilt vs SPY) or CASH (market-timing / rates / dollar call)
    note TEXT,                     -- extensions
    UNIQUE (book, claim_id)
);
CREATE TABLE IF NOT EXISTS skips (
    book TEXT NOT NULL,
    claim_id INTEGER NOT NULL,
    reason TEXT NOT NULL,          -- why an Act-tier call did not open a position
    PRIMARY KEY (book, claim_id)
);
CREATE TABLE IF NOT EXISTS alerts (
    episode_id TEXT PRIMARY KEY,
    sent_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS emails (
    sent_on TEXT PRIMARY KEY,
    episode_id TEXT,
    message_id TEXT
);
CREATE TABLE IF NOT EXISTS pageviews (
    article TEXT NOT NULL,         -- English Wikipedia title
    date TEXT NOT NULL,
    views INTEGER NOT NULL,
    PRIMARY KEY (article, date)
);
"""


def connect() -> sqlite3.Connection:
    DATA.mkdir(exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=120)  # the backfill and weekly job may overlap
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    have = {r[1] for r in con.execute("PRAGMA table_info(positions)")}
    for col in ("exit_reason", "note", "bench"):        # migrate older databases
        if col not in have:
            con.execute(f"ALTER TABLE positions ADD COLUMN {col} TEXT")
    have_notes = {r[1] for r in con.execute("PRAGMA table_info(notes)")}
    for col in ("category", "keywords"):                        # topic tags (categorize.py)
        if col not in have_notes:
            con.execute(f"ALTER TABLE notes ADD COLUMN {col} TEXT")
    if "ex_ante_why" not in {r[1] for r in con.execute("PRAGMA table_info(claims)")}:
        con.execute("ALTER TABLE claims ADD COLUMN ex_ante_why TEXT")
    return con
