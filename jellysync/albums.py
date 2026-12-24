"""Whole albums: work out which album is meant, then queue its songs like any others."""

import json
import re
import unicodedata
import urllib.request
from collections import Counter

from .config import Playlist
from .library import place, safe_name
from .youtube import NOISE, Blocked, Unavailable, YouTubeError

PREFIX = "album:"


def key(text):
    """For comparing names. Ignores "(feat. X)" but keeps "(Instrumental)", "(Deluxe)" and so on."""
    text = "".join(c for c in unicodedata.normalize("NFKD", (text or "").casefold()) if not unicodedata.combining(c))
    text = re.sub(r"[(\[]\s*(feat|ft|with)\b.*?[)\]]", " ", text)
    return " ".join(re.findall(r"\w+", text.replace("’", "'").replace("'", "")))


def from_link(youtube, link):
    """Album info for an album link, or for a link to any song on the album."""
    if m := re.search(r"browse/(MPREb_[\w-]+)", link):
        return youtube.album(m[1])
    if m := re.search(r"[?&]list=(OLAK5uy_[\w-]+)", link):
        info = youtube.album(youtube.music("playlist", m[1])["album"])
        # For a dead link YouTube Music may answer with some other album entirely.
        if info["playlist"] != m[1]:
            raise YouTubeError("that album link is broken; try a link to a song on the album")
        return info
    if m := re.search(r"(?:v=|youtu\.be/|^)([\w-]{11})(?:[?&#]|$)", link):
        return _album_of(youtube, m[1])[1]
    raise YouTubeError(f"that is not an album or song link: {link}")


def _album_of(youtube, vid):
    song = youtube.music("resolve", vid)
    if not song["album"]:
        raise Unavailable(f"no album found for {song['title']}")
    return song, youtube.album(song["album"])


def request(cfg, store, info, log):
    """Queue the songs of an album that the library does not have yet."""
    name = PREFIX + info["id"]
    folder = _folder(cfg, info)
    have = {key(re.sub(r"^\d+[ .-]+(?=\D)", "", f.stem)): f for f in folder.glob("*.m4a")} if folder.is_dir() else {}
    artist = ", ".join(info["artists"]) or "Various Artists"
    total, queued = len(info["tracks"]), 0
    for n, t in enumerate(info["tracks"], 1):
        if not t["id"]:
            log(f"album {info['title']}: {t['title']} is not on YouTube Music")
            continue
        tags = {"title": t["title"], "artist": ", ".join(t["artists"]) or artist, "album": info["title"],
                "album_artist": artist, "track": f"{n}/{total}", "disc": "1/1", "date": info["year"] or ""}
        new = store.add(name, [(t["id"], t["title"])], extra=tags)
        if new and key(t["title"]) in have:
            store.finish(name, t["id"], "duplicate", have[key(t["title"])])
        else:
            queued += new
    store.put_album(info["id"], {**{k: info[k] for k in ("title", "cover")}, "artist": artist, "folder": str(folder)})
    log(f"album {artist} - {info['title']}: {queued} song(s) to fetch, {len(have)} already there")


def _folder(cfg, info):
    """The album's folder. Reuses folders that exist, whatever their capitals and accents."""
    artist = info["artists"][0] if info["artists"] else "Various Artists"
    artist = cfg.artist_folders.get(artist, artist)
    return _existing(_existing(cfg.music_dir, artist), info["title"])


def _existing(parent, name):
    if parent.is_dir():
        for d in sorted(parent.iterdir()):
            if d.is_dir() and key(d.name) and key(d.name) == key(name):
                return d
    return parent / safe_name(name)


def read_inbox(cfg, store, youtube, pl, log):
    """Turn new songs on an "albums" playlist into album requests.

    Saving a whole album puts all its songs here. Looked up one by one, a few of them would
    lead to compilations or other editions, so the album most of them agree on goes first,
    and songs it contains are then settled.
    """
    looked_up = []
    for t in store.due(pl.name):
        if _covered(store, pl, t["video_id"], t["title"], None):
            continue
        try:
            song = youtube.music("resolve", t["video_id"])
            if not song["album"]:
                raise Unavailable("no album found for this song")
            looked_up.append((t, song))
        except Blocked:
            raise
        except YouTubeError as e:
            store.fail(pl.name, t["video_id"], str(e), unavailable=isinstance(e, Unavailable))
            log(f"{pl.name}: {t['title']}: {e}")
    votes = Counter(song["album"] for _, song in looked_up)
    for t, song in sorted(looked_up, key=lambda x: -votes[x[1]["album"]]):
        if _covered(store, pl, t["video_id"], song["title"], song["artists"]):
            continue
        try:
            request(cfg, store, youtube.album(song["album"]), log)
            store.finish(pl.name, t["video_id"], "done")
        except Blocked:
            raise
        except (YouTubeError, OSError) as e:
            store.fail(pl.name, t["video_id"], str(e))
            log(f"{pl.name}: {t['title']}: {e}")


def _covered(store, pl, vid, title, artists):
    """Is this song part of an album that was already requested?"""
    title = key(NOISE.sub("", title))
    for r in store.album_tracks():
        tags = json.loads(r["extra"])
        by = key(tags["artist"]) + " " + key(tags["album_artist"])
        if r["video_id"] == vid or (
                artists and key(r["title"]) == title and any(key(a) and key(a) in by for a in artists)):
            store.finish(pl.name, vid, "done")
            return True
    return False


def as_playlists(store):
    """Albums with songs still to fetch, in the shape the sync loop works on."""
    return [Playlist(PREFIX + a["id"], "", "album", a["info"]) for a in store.albums()
            if store.due(PREFIX + a["id"])]


def add_cover(info, folder, work, log):
    """cover.jpg next to the songs, like the existing albums. Never a reason to fail."""
    if not info["cover"] or not folder.is_dir() or any(folder.glob("cover.*")) or any(folder.glob("folder.*")):
        return
    try:
        url = re.sub(r"=w\d+-h\d+.*$", "=w1200-h1200-l90-rj", info["cover"])
        if not url.startswith("https://"):
            return
        with urllib.request.urlopen(url, timeout=30) as r:
            data = r.read(20_000_000)
        if not data.startswith(b"\xff\xd8"):
            raise OSError("not a JPEG")
        work.mkdir(parents=True, exist_ok=True)
        (work / "cover.jpg").write_bytes(data)
        place(work / "cover.jpg", folder, "cover", "jellysync")
    except (OSError, ValueError) as e:
        log(f"album {info['title']}: no cover this time: {e}")
