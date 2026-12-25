"""Find lyrics for songs Jellyfin has none for, and save them next to the song.

Jellyfin's own plugins give up on songs without an artist tag and on small differences such
as "feat." credits. This looks on LRCLIB, the same free source, but tries sensible variants.
A match needs the right title, artist and length: wrong lyrics are worse than none.
"""

import json
import os
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .albums import key
from .singles import title_key
from .youtube import NOISE

API = "https://lrclib.net/api/search?"
RETRY = [86400, 7 * 86400, 30 * 86400]  # lyrics often appear some time after a release
NOT_ARTISTS = {"Non-Album", "temp", "Compilations", "Christmas", "Classical"}
_CREDITS = re.compile(r"\s*(?:\||;|,|&|\bfeat\b\.?|\bft\b\.?|\bfeaturing\b|\bwith\b|\bx\b|\band\b)\s*", re.I)


class Unreachable(Exception):
    pass


class Busy(Exception):
    pass


def fetch_missing(cfg, store, log, search=None, songs=15, seconds=90, pause=1.0):
    """Look up a few songs that are due; LRCLIB refuses long bursts. Returns how many were found."""
    search = search or _search
    start, looked, found = time.time(), 0, 0
    for path, title, artists, length in _without_lyrics(cfg):
        if looked >= songs or time.time() - start > seconds:
            break
        if not store.lyrics_due(path) or not path.is_file() or _sidecar(path):
            continue
        try:
            best = _look_up(cfg, path, title, artists, length, search, pause)
        except Unreachable as e:
            log(f"lyrics: LRCLIB cannot be reached, will try again: {e}")
            break
        except Busy:
            break  # the next pass carries on
        looked += 1
        if best:
            _save(path, *best)
            found += 1
        store.lyrics_tried(path, bool(best), RETRY)
    if found:
        log(f"lyrics: found for {found} song(s)")
    return found


def _without_lyrics(cfg):
    """Songs in Jellyfin without lyrics. Its database is only read, and closed right away."""
    db = sqlite3.connect(f"file:{cfg.jellyfin_db}?mode=ro", uri=True, timeout=10)
    try:
        rows = db.execute(
            "SELECT Path, Name, Artists, RunTimeTicks FROM TypedBaseItems WHERE type LIKE '%Audio.Audio'"
            " AND guid NOT IN (SELECT ItemId FROM mediastreams WHERE StreamType='Lyric')").fetchall()
    finally:
        db.close()
    return [(Path(p), name or "", artists or "", (ticks or 0) / 1e7) for p, name, artists, ticks in rows
            if p and cfg.music_dir in Path(p).parents]


def _sidecar(path):
    return any(path.with_suffix(e).exists() for e in (".lrc", ".elrc", ".txt"))


def guesses(cfg, path, title, artists):
    """(titles, artists) this song may be listed under."""
    stem = NOISE.sub("", re.sub(r"^\d+[ .-]+(?=\D)", "", path.stem)).strip()
    names = [n for n in _CREDITS.split(artists) if n]
    titles = [NOISE.sub("", title).strip()] if title else []
    m = re.match(r"(.+?)\s*[-–—]\s+(.+)", stem)
    if m and not names:
        names += [n for n in _CREDITS.split(m[1]) if n]
        titles.insert(0, m[2])
    top = path.relative_to(cfg.music_dir).parts[0]
    if top not in NOT_ARTISTS:
        names += [a for a, folder in cfg.artist_folders.items() if folder == top] + [top]
        titles += [re.sub(rf"^{re.escape(top)}\s+", "", t) for t in [stem, *titles]]
    unique = lambda items: [x for i, x in enumerate(items) if key(x) and key(x) not in map(key, items[:i])]
    return unique(titles)[:3], unique(names)


def tag_fits_file(cfg, path, title):
    """False if the tag names another song than the file does: then neither can be trusted."""
    file = key(" ".join(path.relative_to(cfg.music_dir).with_suffix("").parts[1:]))
    words = key(title).split()
    return not words or "".join(words) in file.replace(" ", "") \
        or sum(w in file.split() for w in words) >= 0.6 * len(words)


def _look_up(cfg, path, title, artists, length, search, pause):
    if not tag_fits_file(cfg, path, title):
        return None
    titles, names = guesses(cfg, path, title, artists)
    if not titles or not names or length < 20:
        return None
    asked = set()
    for t in titles:
        plain = re.sub(r"\s*[(\[].*?[)\]]", "", t).strip() or t
        for query in ({"track_name": plain, "artist_name": names[0]}, {"q": f"{names[0]} {plain}"},
                      {"track_name": plain, "artist_name": names[1]} if len(names) > 1 else None):
            if not query or (q := urllib.parse.urlencode(query)) in asked:
                continue
            asked.add(q)
            best = choose(search(q), t, names, length)
            if best:
                return best
            time.sleep(pause)
    return None


def choose(results, title, names, length):
    """(".lrc" or ".txt", text) of the best acceptable result, or None."""
    want, ours, good = title_key(title), {key(n) for n in names}, []
    for r in results:
        theirs = {key(n) for n in [*_CREDITS.split(r.get("artistName") or ""), r.get("artistName") or ""]}
        if title_key(r.get("trackName") or "") != want or not ours & theirs:
            continue
        off = abs((r.get("duration") or 0) - length)
        if r.get("syncedLyrics") and "[" in r["syncedLyrics"] and off <= 3:
            good.append((0, off, ".lrc", r["syncedLyrics"]))
        elif r.get("plainLyrics") and off <= 60:  # no timing to be wrong; videos often run longer
            good.append((1, off, ".txt", r["plainLyrics"]))
    return min(good)[2:] if good else None


def _save(path, suffix, text):
    # Next to the song: the service sees the music and staging folders as different disks.
    tmp = path.with_name(".jellysync-lyrics.part")
    tmp.write_text(text.strip() + "\n", "utf-8")
    try:
        os.link(tmp, path.with_suffix(suffix))  # appears complete, and never replaces a file
    except FileExistsError:
        pass
    finally:
        tmp.unlink(missing_ok=True)


def _search(query):
    request = urllib.request.Request(API + query, headers={"User-Agent": "jellysync/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=20) as r:
            found = json.loads(r.read(5_000_000))
        return found if isinstance(found, list) else []
    except urllib.error.HTTPError as e:
        if e.code in (400, 404):
            return []
        if e.code == 429:
            raise Busy()
        raise Unreachable(f"HTTP {e.code}")
    except (OSError, ValueError) as e:
        raise Unreachable(e)
