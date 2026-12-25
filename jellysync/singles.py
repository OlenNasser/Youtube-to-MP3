"""One copy per recording: the album's copy wins over a loose single.

Two files count as the same only if title, length and audio fingerprint all agree. A single
that is a Jellyfin favourite or in a playlist is left alone, and so is everything whenever
that cannot be checked. Replaced singles are moved aside, never deleted.
"""

import filecmp
import html
import os
import re
import shutil
import sqlite3
import time
import uuid
from pathlib import Path

from .albums import PREFIX, key
from .proc import run
from .youtube import NOISE

SINGLES = "Non-Album"  # where beets files songs without an album
NOT_ALBUMS = {SINGLES, "temp"}
SAME_AUDIO = 0.9       # unrelated songs score about 0.5
VERSIONS = {"live", "remix", "instrumental", "acoustic", "demo", "edit", "extended", "karaoke", "slowed",
            "sped", "reverb", "acapella", "unplugged", "orchestral"}


def set_aside_dir(cfg):
    return cfg.staging_dir / ".replaced-singles"


def title_key(title):
    """(words of the title, kind of version). "Creepin' (Live)" is not "Creepin'"."""
    title = NOISE.sub("", title)
    words = set(key(title).split())
    return key(re.sub(r"[(\[].*?[)\]]", " ", title)) or key(title), frozenset(words & VERSIONS)


def _fingerprint(path):
    r = run(["/usr/bin/fpcalc", "-raw", "-length", "120", path], timeout=120)
    length, codes = re.search(r"DURATION=(\d+)", r.out), re.search(r"FINGERPRINT=([\d,]+)", r.out)
    return (int(length[1]), [int(c) for c in codes[1].split(",")]) if r.ok and length and codes else None


def same_recording(a, b):
    x, y = _fingerprint(a), _fingerprint(b)
    if not x or not y or abs(x[0] - y[0]) > 3:
        return False
    best = 0
    for shift in range(-40, 41):  # about 5 seconds either way, for different lead-ins
        p, q = x[1][max(shift, 0):], y[1][max(-shift, 0):]
        n = min(len(p), len(q))
        if n >= 80:
            best = max(best, 1 - sum((i ^ j).bit_count() for i, j in zip(p, q)) / (32 * n))
    return best >= SAME_AUDIO


def album_copy(cfg, file, title):
    """The album file holding this same recording, or None."""
    wanted = title_key(title)
    for top in sorted(cfg.music_dir.iterdir()):
        if top.name in NOT_ALBUMS or not top.is_dir():
            continue
        for f in top.glob("*/**/*.m4a"):
            if title_key(re.sub(r"^\d+[ .-]+(?=\D)", "", f.stem)) == wanted and same_recording(file, f):
                return f
    return None


def replace_singles(cfg, store, beets, log):
    """Set aside singles that finished albums now contain. Each album is looked at once,
    or daily while a single is being kept, in case it leaves its playlist."""
    today = time.strftime("%Y-%m-%d")
    for a in store.albums():
        songs = [t for t in store.album_tracks() if t["playlist"] == PREFIX + a["id"]
                 and t["path"] and Path(t["path"]).is_file()]
        if not songs or a["info"].get("singles_checked") in (len(songs), today):
            continue
        keeping = False
        singles = beets.singles(cfg.music_dir / SINGLES)
        for t in songs:
            for item, path, title in singles:
                if title_key(title) != title_key(t["title"]) or not path.is_file() or not same_recording(path, t["path"]):
                    continue
                kept = _wanted_in_jellyfin(cfg, path)
                if kept:
                    keeping = True
                    log(f"{title}: kept the single as well, because {kept}")
                    continue
                _set_aside(cfg, path)
                beets.forget(item)
                store.moved(path, t["path"])
                log(f"{title}: the copy on {a['info']['title']} replaces the single")
        store.put_album(a["id"], {**a["info"], "singles_checked": today if keeping else len(songs)})


def _set_aside(cfg, path):
    dest = set_aside_dir(cfg) / path.relative_to(cfg.music_dir)
    dest.parent.mkdir(parents=True, exist_ok=True)
    n = 1
    while dest.exists():
        n += 1
        dest = dest.with_name(f"{path.stem} ({n}){path.suffix}")
    # Copy, check, then remove: to the service these folders are different disks.
    part = dest.with_name(dest.name + ".part")
    shutil.copy2(path, part)
    with open(part, "rb") as f:
        os.fsync(f.fileno())
    if not filecmp.cmp(path, part, shallow=False):
        raise OSError(f"copying {path.name} went wrong; it was left where it is")
    os.rename(part, dest)
    path.unlink()
    try:
        path.parent.rmdir()  # only succeeds if nothing else is in there
    except OSError:
        pass


def _wanted_in_jellyfin(cfg, path):
    """Why this file must stay, or None. Any doubt is a reason to keep it."""
    if not cfg.jellyfin_db:
        return "Jellyfin's favourites cannot be checked"
    try:
        db = sqlite3.connect(f"file:{cfg.jellyfin_db}?mode=ro", uri=True, timeout=10)
        try:
            row = db.execute("SELECT guid, UserDataKey FROM TypedBaseItems WHERE Path=?", (str(path),)).fetchone()
            if not row:
                return "Jellyfin does not know it yet"
            if db.execute("SELECT 1 FROM UserDatas WHERE isFavorite=1 AND key IN (?,?)",
                          (str(uuid.UUID(bytes_le=row[0])), row[1])).fetchone():
                return "it is a favourite"
        finally:
            db.close()
        folder = cfg.jellyfin_db.parent / "playlists"
        for f in [f for d in os.scandir(folder) if d.is_dir() for f in Path(d.path).glob("*.xml")]:
            if str(path) in html.unescape(f.read_text("utf-8")):
                return "it is in a playlist"
    except (sqlite3.Error, OSError, ValueError, TypeError) as e:
        return f"Jellyfin's favourites cannot be checked ({e})"
    return None
