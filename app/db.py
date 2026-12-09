"""SQLite persistence. One file, no ORM; the schema is small enough to read in full."""
from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY,
    code        TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    venue       TEXT NOT NULL DEFAULT '',
    starts_at   TEXT NOT NULL DEFAULT '',
    courts      INTEGER NOT NULL DEFAULT 4,
    court_list  TEXT NOT NULL DEFAULT '',   -- comma-separated court names, e.g. "3,5,6"
    rounds      INTEGER NOT NULL DEFAULT 5,
    played      INTEGER NOT NULL DEFAULT 0, -- rounds already played; redraws keep these
    round_minutes    INTEGER NOT NULL DEFAULT 12,  -- length of a round on the clock
    round_started_at TEXT NOT NULL DEFAULT '',     -- when the current round's clock started; '' = not running
    divisions   TEXT NOT NULL DEFAULT '',   -- JSON list of {name,min,max}; empty = one open draw
    min_matches INTEGER NOT NULL DEFAULT 0, -- guarantee to flag on the draw; 0 = off
    ask_member  INTEGER NOT NULL DEFAULT 0, -- ask member / guest on sign-in
    format      TEXT NOT NULL DEFAULT 'americano',
    status      TEXT NOT NULL DEFAULT 'open',
    webhook_url TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS players (
    id          INTEGER PRIMARY KEY,
    event_id    INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    token       TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    level       REAL NOT NULL,
    confidence  TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'self',   -- playtomic | self | import
    division    TEXT NOT NULL DEFAULT '',       -- '' = automatic from level
    membership  TEXT NOT NULL DEFAULT '',       -- member | guest | ''
    status      TEXT NOT NULL DEFAULT 'in',     -- in | absent
    phone       TEXT NOT NULL DEFAULT '',
    sync_state  TEXT NOT NULL DEFAULT 'pending',
    sync_note   TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS players_event ON players(event_id, created_at);
CREATE TABLE IF NOT EXISTS scores (
    event_id    INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    division    TEXT NOT NULL,
    round       INTEGER NOT NULL,
    court       TEXT NOT NULL,
    home        INTEGER NOT NULL,
    away        INTEGER NOT NULL,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (event_id, division, round, court)
);
CREATE TABLE IF NOT EXISTS photos (
    id          INTEGER PRIMARY KEY,
    event_id    INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    filename    TEXT NOT NULL,
    caption     TEXT NOT NULL DEFAULT '',
    is_cover    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fixtures (
    id          INTEGER PRIMARY KEY,
    event_id    INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    payload     TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
"""

# Columns added after the first release, applied to older databases on startup.
MIGRATIONS: dict[str, list[str]] = {
    "players.source": [
        "ALTER TABLE players ADD COLUMN source TEXT NOT NULL DEFAULT 'self'",
        # pre-Playtomic rows stored the 1–7 picker index; move them onto the 0–7 scale
        "UPDATE players SET level = level - 0.5 WHERE level = CAST(level AS INTEGER) AND level BETWEEN 1 AND 7",
    ],
    "players.division": ["ALTER TABLE players ADD COLUMN division TEXT NOT NULL DEFAULT ''"],
    "players.membership": ["ALTER TABLE players ADD COLUMN membership TEXT NOT NULL DEFAULT ''"],
    "players.status": ["ALTER TABLE players ADD COLUMN status TEXT NOT NULL DEFAULT 'in'"],
    "events.court_list": ["ALTER TABLE events ADD COLUMN court_list TEXT NOT NULL DEFAULT ''"],
    "events.played": ["ALTER TABLE events ADD COLUMN played INTEGER NOT NULL DEFAULT 0"],
    "events.divisions": ["ALTER TABLE events ADD COLUMN divisions TEXT NOT NULL DEFAULT ''"],
    "events.min_matches": ["ALTER TABLE events ADD COLUMN min_matches INTEGER NOT NULL DEFAULT 0"],
    "events.ask_member": ["ALTER TABLE events ADD COLUMN ask_member INTEGER NOT NULL DEFAULT 0"],
    "events.round_minutes": ["ALTER TABLE events ADD COLUMN round_minutes INTEGER NOT NULL DEFAULT 12"],
    "events.round_started_at": ["ALTER TABLE events ADD COLUMN round_started_at TEXT NOT NULL DEFAULT ''"],
}

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O/1/I/L, read aloud at a desk


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def new_event_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(5))


def new_token() -> str:
    return secrets.token_urlsafe(12)


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        path = Path(current_app.config["DATABASE"])
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, detect_types=sqlite3.PARSE_DECLTYPES)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        g.db = conn
    return g.db


def close_db(_exc=None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db() -> None:
    conn = get_db()
    conn.executescript(SCHEMA)
    for key, stmts in MIGRATIONS.items():
        table, col = key.split(".")
        have = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if col not in have:
            for stmt in stmts:
                conn.execute(stmt)
    # events created before named courts get "1..n"
    for row in conn.execute("SELECT id, courts FROM events WHERE court_list = ''").fetchall():
        names = ",".join(str(i) for i in range(1, row["courts"] + 1))
        conn.execute("UPDATE events SET court_list=? WHERE id=?", (names, row["id"]))
    conn.commit()


def init_app(app) -> None:
    app.teardown_appcontext(close_db)
    with app.app_context():
        init_db()
