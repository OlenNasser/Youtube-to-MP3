"""What we know about every song, kept in SQLite so a crash or power cut loses nothing.

The old setup remembered only HOW MANY songs a playlist had. This remembers WHICH
songs, and a song is "done" only once its file has been seen in the library.
"""

import json
import sqlite3
import time

# Track states:
#   pending      wanted, not in the library yet (may be waiting for a retry)
#   unavailable  YouTube says it does not exist or is private; rechecked weekly
#   done         file confirmed in the library
#   duplicate    beets already had this song, so our copy was discarded
#   adopted      was handled by the old setup before this one took over
WANTED = ("pending", "unavailable")

RETRY_DELAYS = [10 * 60, 30 * 60, 2 * 3600, 6 * 3600, 24 * 3600]
UNAVAILABLE_DELAY = 7 * 86400


class Store:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS tracks (
                playlist TEXT NOT NULL, video_id TEXT NOT NULL, title TEXT,
                state TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0, next_try REAL NOT NULL DEFAULT 0,
                last_error TEXT, path TEXT, added REAL NOT NULL, updated REAL NOT NULL,
                PRIMARY KEY (playlist, video_id));
            CREATE TABLE IF NOT EXISTS health (
                part TEXT PRIMARY KEY, last_ok REAL, failing_since REAL,
                last_error TEXT, notified REAL);
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS lyrics (path TEXT PRIMARY KEY, found INT, tries INT, next_try REAL);
            CREATE TABLE IF NOT EXISTS albums (id TEXT PRIMARY KEY, info TEXT NOT NULL, added REAL NOT NULL);
        """)
        if "extra" not in [c["name"] for c in self.db.execute("PRAGMA table_info(tracks)")]:
            self.db.execute("ALTER TABLE tracks ADD COLUMN extra TEXT")  # tags for album songs

    def close(self):
        self.db.close()

    # --- tracks ---------------------------------------------------------------

    def playlist_known(self, playlist):
        return self.db.execute("SELECT 1 FROM tracks WHERE playlist=? LIMIT 1", (playlist,)).fetchone() is not None

    def add(self, playlist, entries, state="pending", extra=None):
        """Record songs not seen before. Returns how many were new."""
        now, new = time.time(), 0
        self.db.execute("BEGIN IMMEDIATE")
        try:
            for vid, title in entries:
                new += self.db.execute(
                    "INSERT OR IGNORE INTO tracks (playlist, video_id, title, state, extra, added, updated)"
                    " VALUES (?,?,?,?,?,?,?)",
                    (playlist, vid, title, state, json.dumps(extra) if extra else None, now, now)).rowcount
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return new

    def due(self, playlist, now=None):
        return self.db.execute(
            "SELECT * FROM tracks WHERE playlist=? AND state IN ('pending','unavailable')"
            " AND next_try<=? ORDER BY added, rowid", (playlist, now or time.time())).fetchall()

    def set_path(self, playlist, vid, path):
        self._update(playlist, vid, path=str(path))

    def finish(self, playlist, vid, state, path=None):
        self._update(playlist, vid, state=state, path=str(path) if path else None, last_error=None)

    def fail(self, playlist, vid, error, unavailable=False):
        n = self.db.execute("SELECT attempts FROM tracks WHERE playlist=? AND video_id=?",
                            (playlist, vid)).fetchone()["attempts"]
        delay = UNAVAILABLE_DELAY if unavailable else RETRY_DELAYS[min(n, len(RETRY_DELAYS) - 1)]
        self._update(playlist, vid, state="unavailable" if unavailable else "pending",
                     attempts=n + 1, next_try=time.time() + delay, last_error=error)

    def retry_now(self):
        return self.db.execute("UPDATE tracks SET next_try=0, attempts=0, state='pending'"
                               " WHERE state IN ('pending','unavailable')").rowcount

    def _update(self, playlist, vid, **cols):
        cols["updated"] = time.time()
        self.db.execute(f"UPDATE tracks SET {', '.join(c + '=?' for c in cols)}"
                        " WHERE playlist=? AND video_id=?", (*cols.values(), playlist, vid))

    def counts(self, playlist):
        return dict(self.db.execute(
            "SELECT state, COUNT(*) FROM tracks WHERE playlist=? GROUP BY state", (playlist,)).fetchall())

    def wanted(self):
        return self.db.execute("SELECT * FROM tracks WHERE state IN ('pending','unavailable')"
                               " ORDER BY playlist, added").fetchall()

    # --- albums ---------------------------------------------------------------

    def put_album(self, album_id, info):
        self.db.execute("INSERT INTO albums VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET info=excluded.info",
                        (album_id, json.dumps(info), time.time()))

    def albums(self):
        return [{"id": r["id"], "info": json.loads(r["info"])}
                for r in self.db.execute("SELECT * FROM albums ORDER BY added")]

    def moved(self, old, new):
        self.db.execute("UPDATE tracks SET path=? WHERE path=?", (str(new), str(old)))

    def album_tracks(self):
        return self.db.execute("SELECT * FROM tracks WHERE playlist LIKE 'album:%'").fetchall()

    # --- lyrics ---------------------------------------------------------------

    def lyrics_due(self, path):
        r = self.db.execute("SELECT next_try FROM lyrics WHERE path=?", (str(path),)).fetchone()
        return not r or r["next_try"] <= time.time()

    def lyrics_tried(self, path, found, delays):
        r = self.db.execute("SELECT tries FROM lyrics WHERE path=?", (str(path),)).fetchone()
        tries = r["tries"] if r else 0
        self.db.execute("INSERT OR REPLACE INTO lyrics VALUES (?,?,?,?)",
                        (str(path), found, tries + 1, time.time() + delays[min(tries, len(delays) - 1)]))

    def lyrics_counts(self):
        return self.db.execute("SELECT COALESCE(SUM(found),0), COUNT(*) FROM lyrics").fetchone()

    # --- health ---------------------------------------------------------------

    def ok(self, part):
        self.db.execute("INSERT INTO health (part, last_ok) VALUES (?,?) ON CONFLICT(part) DO UPDATE"
                        " SET last_ok=excluded.last_ok, failing_since=NULL, last_error=NULL",
                        (part, time.time()))

    def bad(self, part, error):
        self.db.execute("INSERT INTO health (part, failing_since, last_error) VALUES (?,?,?)"
                        " ON CONFLICT(part) DO UPDATE SET last_error=excluded.last_error,"
                        " failing_since=COALESCE(failing_since, excluded.failing_since)",
                        (part, time.time(), error))

    def health(self):
        return self.db.execute("SELECT * FROM health ORDER BY part").fetchall()

    def keep_only(self, parts):
        """Forget the health of anything no longer in the config, so it cannot raise alarms."""
        for h in self.health():
            if h["part"] not in parts:
                self.db.execute("DELETE FROM health WHERE part=?", (h["part"],))

    def set_notified(self, part, when):
        self.db.execute("UPDATE health SET notified=? WHERE part=?", (when, part))

    # --- meta -----------------------------------------------------------------

    def get(self, key, default=None):
        r = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(r["value"]) if r else default

    def put(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, json.dumps(value)))
