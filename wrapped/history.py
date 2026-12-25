"""Our own permanent copy of the listening history."""
import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS plays (
    started TEXT NOT NULL, user_id TEXT NOT NULL, item_id TEXT NOT NULL,
    duration INTEGER NOT NULL, item_name TEXT, client TEXT, device TEXT, method TEXT,
    title TEXT, artist TEXT, album_artist TEXT, album TEXT, length REAL, path TEXT,
    released INTEGER, resolved INTEGER NOT NULL,
    PRIMARY KEY (started, user_id, item_id));
CREATE TABLE IF NOT EXISTS snapshots (
    day TEXT NOT NULL, song_key TEXT NOT NULL, title TEXT, artist TEXT, album_artist TEXT,
    album TEXT, path TEXT, plays INTEGER, favorite INTEGER, last_played TEXT,
    PRIMARY KEY (day, song_key));
CREATE TABLE IF NOT EXISTS ignored (
    first TEXT NOT NULL, last TEXT NOT NULL, title TEXT NOT NULL, PRIMARY KEY (first, last, title));
CREATE TABLE IF NOT EXISTS genres (artist TEXT PRIMARY KEY, genres TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def connect(path):
    """Open (creating if needed) the history database, private to this user."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    db = sqlite3.connect(path, timeout=30, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def get_meta(db, key, default=None):
    row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_meta(db, key, value):
    db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, str(value)))
