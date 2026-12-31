"""Read-only look into Jellyfin's own database, `jellyfin.db` (Jellyfin 10.11 and later).

Nothing here ever writes. Everything raises sqlite3.Error or OSError if it cannot be read.
"""

import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

AUDIO = "MediaBrowser.Controller.Entities.Audio.Audio"
LYRIC = 5  # MediaStreamInfos.StreamType
# Plays and favourites Jellyfin could not match to a song are parked under this item.
# The upgrade from 10.10 did that to some that do belong to one; CustomDataKey still says which.
PARKED = "00000000-0000-0000-0000-000000000001"
# The SmartLists add-on ends the names of its self-updating playlists with this.
SMART = "[Smart]"


@contextmanager
def reading(path, timeout=10):
    """A connection that sees one unchanging state of the database."""
    db = _open(Path(path).resolve(), timeout)
    try:
        yield db
    finally:
        db.close()


def _open(path, timeout, tries=20):
    for left in reversed(range(tries)):
        db = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=timeout, isolation_level=None)
        try:
            db.execute("BEGIN")
            db.execute("SELECT 1 FROM sqlite_master").fetchone()
            return db
        except sqlite3.Error as e:
            db.close()
            code = getattr(e, "sqlite_errorcode", 0) & 0xFF
            if code not in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN) or not path.is_file():
                raise
            # While Jellyfin is idle its helper files (-wal, -shm) are gone, and SQLite cannot open
            # the database without creating them, which only Jellyfin may do in its folder.
            copy = _idle_copy(path)
            if copy:
                return copy
            if not left:
                raise
        time.sleep(0.25)


def _idle_copy(path):
    """The whole database in memory, or None if Jellyfin was writing to it meanwhile."""
    wal = path.with_name(path.name + "-wal")
    if wal.exists() and wal.stat().st_size:
        return None
    before = path.stat()
    if abs(time.time() - before.st_mtime) < 0.1:
        return None  # too fresh to notice another write by its time
    data = bytearray(path.read_bytes())
    after = path.stat()
    if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size) or len(data) != after.st_size:
        return None
    if data[18:20] == b"\2\2":
        data[18:20] = b"\1\1"  # "needs no helper files"; SQLite's documented way for copies in memory
    db = sqlite3.connect(":memory:", isolation_level=None)
    try:
        db.deserialize(bytes(data))
        db.execute("SELECT 1 FROM sqlite_master").fetchone()
        return db
    except BaseException:
        db.close()
        raise


def without_lyrics(path):
    """[(path, title, artists, length in ticks)] of the songs that have no lyrics."""
    with reading(path) as db:
        return db.execute(
            "SELECT Path, Name, Artists, RunTimeTicks FROM BaseItems WHERE Type=? AND Path IS NOT NULL"
            " AND Id NOT IN (SELECT ItemId FROM MediaStreamInfos WHERE StreamType=?)", (AUDIO, LYRIC)).fetchall()


def unknown(path, files):
    """Those of the files that Jellyfin does not list."""
    with reading(path) as db:
        known = {p for p, in db.execute("SELECT Path FROM BaseItems WHERE Type=?", (AUDIO,))}
    return [f for f in files if str(f) not in known]


def is_smart(playlist):
    """Whether a playlist fills itself. Nobody picked its songs, so it is no reason to keep one."""
    return bool(playlist) and playlist.strip().endswith(SMART)


def wanted(path, file):
    """Why somebody would miss this file in Jellyfin, or None."""
    with reading(path) as db:
        ids = [i for i, in db.execute("SELECT Id FROM BaseItems WHERE Path=?", (str(file),))]
        if not ids:
            return "Jellyfin does not know it yet"
        for i in ids:
            if db.execute("SELECT 1 FROM UserData WHERE IsFavorite=1 AND (ItemId=? OR ItemId=? AND lower(CustomDataKey)=?)",
                          (i, PARKED, i.lower())).fetchone():
                return "it is a favourite"
            lists = db.execute("SELECT p.Name FROM LinkedChildren l LEFT JOIN BaseItems p ON p.Id=l.ParentId"
                               " WHERE l.ChildId=?", (i,)).fetchall()
            if not all(is_smart(name) for name, in lists):
                return "it is in a playlist"
    return None
