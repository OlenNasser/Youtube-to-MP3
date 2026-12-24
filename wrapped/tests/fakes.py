"""Invented Jellyfin databases for the tests."""
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

from wrapped.paths import Paths

USER = "u1"


def item_id(n):
    return uuid.UUID(int=n + 1).hex


class Server:
    def __init__(self, root):
        self.paths = Paths(jellyfin=Path(root) / "jellyfin", state=Path(root) / "state")
        (self.paths.jellyfin / "data").mkdir(parents=True)
        self.run(self.paths.playback_db,
                 "CREATE TABLE PlaybackActivity (DateCreated, UserId, ItemId, ItemType, ItemName,"
                 " PlaybackMethod, ClientName, DeviceName, PlayDuration INT)")
        self.run(self.paths.library_db,
                 "CREATE TABLE TypedBaseItems (guid BLOB, type, Name, Path, Album, Artists,"
                 " AlbumArtists, RunTimeTicks, ProductionYear, UserDataKey, Images, DateCreated)")
        self.run(self.paths.library_db,
                 "CREATE TABLE UserDatas (key, userId, playCount, lastPlayedDate, isFavorite)")

    def run(self, path, sql, args=()):
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(sql, args)

    def song(self, n, title, artist="Nobody", album="Blank", seconds=200, count=None):
        key = f"{artist}-{album}-{title}"
        self.run(self.paths.library_db, "INSERT INTO TypedBaseItems VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
            uuid.UUID(hex=item_id(n)).bytes_le, "MediaBrowser.Controller.Entities.Audio.Audio",
            title, f"/srv/music/{artist}/{album}/{title}.m4a", album, artist, artist,
            seconds * 10**7, 2020, key, None, "2025-08-01 00:00:00"))
        if count is not None:
            for each in (key, str(uuid.UUID(hex=item_id(n)))):
                self.run(self.paths.library_db, "INSERT INTO UserDatas VALUES (?,1,?,?,0)",
                         (each, count, "2026-10-01T00:00:00Z"))

    def remove_song(self, n):
        self.run(self.paths.library_db, "DELETE FROM TypedBaseItems WHERE guid=?",
                 (uuid.UUID(hex=item_id(n)).bytes_le,))

    def play(self, when, n, seconds, name="Nobody - Gone (Blank)", kind="Audio"):
        self.run(self.paths.playback_db, "INSERT INTO PlaybackActivity VALUES (?,?,?,?,?,?,?,?,?)",
                 (when, USER, item_id(n), kind, name, "DirectPlay", "app", "phone", seconds))
