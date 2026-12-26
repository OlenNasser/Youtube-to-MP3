"""Invented Jellyfin databases for the tests."""
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

from jellysync.jellyfin import PARKED
from wrapped.paths import Paths

USER = "u1"


def item_id(n):
    return uuid.UUID(int=n + 1000).hex


def guid(n):
    """The way Jellyfin writes the same id in its library."""
    return str(uuid.UUID(hex=item_id(n))).upper()


def old_library(path, n, title, count):
    """A library copy from Jellyfin 10.10, holding one song."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE items (guid BLOB, type, Name, Path, Album, Artists,"
                   " AlbumArtists, RunTimeTicks, ProductionYear, UserDataKey, Images, DateCreated)")
        db.execute("CREATE TABLE userdatas (key, userId, playCount, lastPlayedDate, isFavorite)")
        db.execute("INSERT INTO items VALUES (?,'MediaBrowser.Controller.Entities.Audio.Audio',?,?,'Blank','Nobody',"
                   "'Nobody',2000000000,2020,'k',NULL,'2025-08-01 00:00:00')",
                   (uuid.UUID(hex=item_id(n)).bytes_le, title, f"/srv/music/{title}.m4a"))
        for key in ("k", guid(n).lower()):
            db.execute("INSERT INTO userdatas VALUES (?,1,?,'2026-10-01T00:00:00Z',0)", (key, count))


class Server:
    def __init__(self, root):
        self.paths = Paths(jellyfin=Path(root) / "jellyfin", state=Path(root) / "state")
        (self.paths.jellyfin / "data").mkdir(parents=True)
        self.run(self.paths.playback_db,
                 "CREATE TABLE PlaybackActivity (DateCreated, UserId, ItemId, ItemType, ItemName,"
                 " PlaybackMethod, ClientName, DeviceName, PlayDuration INT)")
        self.run(self.paths.library_db,
                 "CREATE TABLE BaseItems (Id, Type, Name, Path, Album, Artists,"
                 " AlbumArtists, RunTimeTicks, ProductionYear, DateCreated)")
        self.run(self.paths.library_db, "CREATE TABLE BaseItemImageInfos (ItemId, ImageType, Path)")
        self.run(self.paths.library_db, "CREATE TABLE UserData"
                 " (ItemId, CustomDataKey, UserId, PlayCount, LastPlayedDate, IsFavorite)")

    def run(self, path, sql, args=()):
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(sql, args)

    def song(self, n, title, artist="Nobody", album="Blank", seconds=200, count=None):
        key = f"{artist}-{album}-{title}"
        self.run(self.paths.library_db, "INSERT INTO BaseItems VALUES (?,?,?,?,?,?,?,?,?,?)", (
            guid(n), "MediaBrowser.Controller.Entities.Audio.Audio",
            title, f"/srv/music/{artist}/{album}/{title}.m4a", album, artist, artist,
            seconds * 10**7, 2020, "2025-08-01 00:00:00"))
        if count is not None:
            self.count(guid(n), key, count)
            self.count(PARKED, guid(n).lower(), count)  # as left behind by the upgrade from 10.10

    def count(self, item, key, plays, favorite=0):
        self.run(self.paths.library_db, "INSERT INTO UserData VALUES (?,?,?,?,?,?)",
                 (item, key, USER, plays, "2026-10-01 00:00:00", favorite))

    def remove_song(self, n):
        self.run(self.paths.library_db, "DELETE FROM BaseItems WHERE Id=?", (guid(n),))

    def play(self, when, n, seconds, name="Nobody - Gone (Blank)", kind="Audio"):
        self.run(self.paths.playback_db, "INSERT INTO PlaybackActivity VALUES (?,?,?,?,?,?,?,?,?)",
                 (when, USER, item_id(n), kind, name, "DirectPlay", "app", "phone", seconds))
