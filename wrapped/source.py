"""Read-only access to the Playback Reporting and Jellyfin library databases."""
import sqlite3
import uuid
from pathlib import Path

from jellysync import jellyfin


class SourceError(Exception):
    pass


AUDIO = "MediaBrowser.Controller.Entities.Audio.Audio"

PLAY_COLUMNS = ("DateCreated", "UserId", "ItemId", "ItemType", "ItemName",
                "PlaybackMethod", "ClientName", "DeviceName", "PlayDuration")
ITEM_COLUMNS = ("guid", "type", "Name", "Path", "Album", "Artists", "AlbumArtists",
                "RunTimeTicks", "ProductionYear", "UserDataKey", "Images", "DateCreated")
USER_COLUMNS = ("key", "userId", "playCount", "lastPlayedDate", "isFavorite")


def _read(path, wanted):
    """Run one query per (table, columns, where) after checking the table's shape."""
    path = Path(path)
    if not path.is_file():
        raise SourceError(f"missing database: {path}")
    try:
        with jellyfin.reading(path) as db:
            out = []
            for table, columns, where in wanted:
                have = {r[1].lower() for r in db.execute(f"PRAGMA table_info({table})")}
                missing = [c for c in columns if c.lower() not in have]
                if missing:
                    raise SourceError(
                        f"{path.name}: table {table} has changed shape; missing {', '.join(missing)}")
                out.append(db.execute(f"SELECT {','.join(columns)} FROM {table} {where}").fetchall())
            return out
    except (sqlite3.Error, OSError) as error:
        raise SourceError(f"cannot read {path}: {error}") from error


def read_plays(path):
    rows = _read(path, [("PlaybackActivity", PLAY_COLUMNS, "WHERE ItemType='Audio'")])[0]
    return [dict(zip(PLAY_COLUMNS, row)) for row in rows]


class Library:
    def __init__(self, items, userdata):
        self.items = {}      # ItemId hex -> audio item
        self.artists = []
        self.albums = []
        self.first_added = None
        for row in items:
            item = dict(zip(ITEM_COLUMNS, row))
            kind = item["type"] or ""
            if kind == AUDIO:
                item["id"] = uuid.UUID(bytes_le=bytes(item["guid"])).hex
                self.items[item["id"]] = item
                added = item["DateCreated"]
                if added and added > "2000" and (not self.first_added or added < self.first_added):
                    self.first_added = added
            elif kind.endswith(".MusicArtist"):
                self.artists.append(item)
            elif kind.endswith(".MusicAlbum"):
                self.albums.append(item)
        self.userdata = [dict(zip(USER_COLUMNS, row)) for row in userdata]

    def lifetime(self):
        """(user, [song counts]) for the user who plays most.

        A song's count can be there twice, under the item's GUID and under its UserDataKey,
        so the two are combined with max(), never added.
        """
        totals = {}
        for row in self.userdata:
            totals[row["userId"]] = totals.get(row["userId"], 0) + (row["playCount"] or 0)
        if not totals:
            return None, []
        user = max(totals, key=totals.get)
        rows = {}
        for row in self.userdata:
            if row["userId"] == user:
                rows.setdefault(row["key"], []).append(row)
        songs = {}
        for item in self.items.values():
            key = item["UserDataKey"] or item["id"]
            found = [r for k in (str(uuid.UUID(hex=item["id"])), key) for r in rows.get(k, [])]
            if not found:
                continue
            count = max(r["playCount"] or 0 for r in found)
            favorite = max(r["isFavorite"] or 0 for r in found)
            old = songs.get(key)
            if old:
                count = max(count, old["plays"])
                favorite = max(favorite, old["favorite"])
            elif not count and not favorite:
                continue
            songs[key] = {
                "song_key": key, "title": item["Name"], "artist": item["Artists"],
                "album_artist": item["AlbumArtists"], "album": item["Album"],
                "path": item["Path"], "plays": count, "favorite": favorite,
                "last_played": max((r["lastPlayedDate"] or "" for r in found), default=""),
            }
        return user, list(songs.values())


def read_library(path):
    """Jellyfin's current library, in the shape the older copies have."""
    where = "WHERE Type LIKE 'MediaBrowser.Controller.Entities.Audio.%'"
    items, images, users = _read(path, [
        ("BaseItems", ("Id", *ITEM_COLUMNS[1:9], "DateCreated"), where),
        ("BaseItemImageInfos", ("ItemId", "Path"), "WHERE ImageType=0"),
        ("UserData", ("ItemId", "CustomDataKey", "UserId", "PlayCount", "LastPlayedDate", "IsFavorite"), "")])
    keys, userdata = {}, []
    for item, key, *rest in users:
        userdata.append((key, *rest))
        if item != jellyfin.PARKED:
            keys[item] = key
            userdata.append((item.lower(), *rest))
    images = {item: f"{file}*0*Primary" for item, file in images}
    return Library([(uuid.UUID(row[0]).bytes_le, *row[1:9], keys.get(row[0]), images.get(row[0]), row[9])
                    for row in items], userdata)


def read_old_library(path):
    """A copy made from Jellyfin 10.10's library.db, kept in the seed folder."""
    where = "WHERE type LIKE 'MediaBrowser.Controller.Entities.Audio.%'"
    return Library(*_read(path, [("items", ITEM_COLUMNS, where), ("userdatas", USER_COLUMNS, "")]))
