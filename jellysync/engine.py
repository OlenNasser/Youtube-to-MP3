"""One sync pass: find wanted songs, fetch each, file it, confirm it, record it."""

import fcntl
import json
import shutil
import time
from contextlib import contextmanager
from pathlib import Path

from . import albums, singles
from .library import Beets, LibraryError, place
from .youtube import Blocked, Unavailable, YouTube, YouTubeError

# A song that failed this often is reported. It is still retried daily after that.
WORRY_AFTER = 4


class Busy(Exception):
    pass


@contextmanager
def lock(cfg, name):
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    with open(cfg.state_dir / f"{name}.lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy(f"another {name} is already running")
        yield


def sync(cfg, store, log, youtube=None, beets=None, pause=2):
    """Returns True if nothing went wrong in this pass."""
    youtube = youtube or YouTube(cfg.runtime)
    beets = beets or Beets(cfg)
    if not store.get("adopted"):
        raise RuntimeError("first run 'jellysync adopt', so songs you already have are not downloaded again")
    if not cfg.music_dir.is_dir():
        raise RuntimeError(f"music folder {cfg.music_dir} is missing")
    free = shutil.disk_usage(cfg.music_dir).free / 1e9
    if free < cfg.min_free_gb:
        store.bad("disk", f"only {free:.1f} GB free")
        log(f"stopping: only {free:.1f} GB free, {cfg.min_free_gb} GB wanted")
        return False
    store.ok("disk")

    clean, refused = True, False
    for pl in cfg.playlists:
        part = f"playlist:{pl.name}"
        try:
            new = store.add(pl.name, youtube.playlist(pl.url, allow_empty=pl.mode == "albums"))
            store.ok(part)
            if new:
                log(f"{pl.name}: {new} new song(s)")
        except YouTubeError as e:
            clean = False
            store.bad(part, str(e))
            log(f"{pl.name}: could not read the playlist: {e}")
            if isinstance(e, Blocked):
                refused = True
                break
        if pl.mode == "albums":
            try:
                albums.read_inbox(cfg, store, youtube, pl, log)
            except Blocked as e:
                log(f"{pl.name}: YouTube or the network refused: {e}")
                refused = True
                break
            continue
        # Songs already on the list are still due, even if reading it failed just now.
        if not _fetch_due(cfg, store, log, youtube, beets, pl, pause):
            refused = True
            break

    if not refused:
        refused = not fetch_albums(cfg, store, log, youtube, beets, pause)

    stuck = [t for t in store.wanted() if t["state"] == "pending" and t["attempts"] >= WORRY_AFTER]
    if stuck:
        store.bad("songs", f"{len(stuck)} song(s) keep failing, e.g. {stuck[0]['title']}: {stuck[0]['last_error']}")
    else:
        store.ok("songs")
    return clean and not refused


def fetch_albums(cfg, store, log, youtube, beets, pause=2):
    for pl in albums.as_playlists(store):
        info, pl.folder = pl.folder, Path(pl.folder["folder"])
        going = _fetch_due(cfg, store, log, youtube, beets, pl, pause)
        albums.add_cover(info, pl.folder, cfg.work_dir / "cover", log)
        shutil.rmtree(cfg.work_dir / "cover", ignore_errors=True)
        if not going:
            return False
    try:
        singles.replace_singles(cfg, store, beets, log)
    except (LibraryError, OSError) as e:
        log(f"could not compare singles with albums, will retry: {e}")
    return True


def _fetch_due(cfg, store, log, youtube, beets, pl, pause):
    """Returns False if YouTube is refusing us and the pass should stop."""
    label = pl.folder.name if pl.mode == "album" else pl.name
    for t in store.due(pl.name):
        vid, title = t["video_id"], t["title"]
        try:
            state, path = _fetch(cfg, store, youtube, beets, pl, t)
            store.finish(pl.name, vid, state, path)
            log(f"{label}: {title}: " + (f"added {path}" if state == "done" else "already in the library"))
        except Blocked as e:
            store.put("want_update", True)
            # Move this song back in the queue, or one that always fails like this would
            # block every song behind it.
            store.fail(pl.name, vid, str(e))
            log(f"{label}: stopping this pass, YouTube or the network refused: {e}")
            return False
        except Unavailable as e:
            store.fail(pl.name, vid, str(e), unavailable=True)
            log(f"{label}: {title}: not available on YouTube, will check again in a week")
        except (YouTubeError, LibraryError, OSError) as e:
            if isinstance(e, YouTubeError):
                store.put("want_update", True)
            store.fail(pl.name, vid, str(e))
            log(f"{label}: {title}: failed, will retry: {e}")
        time.sleep(pause)
    return True


def _fetch(cfg, store, youtube, beets, pl, t):
    vid = t["video_id"]
    # Did an earlier run file this song and then die before writing it down?
    done = beets.find(vid) if pl.mode == "beets" else _existing(t["path"])
    if done:
        return "done", done
    work = cfg.work_dir / vid
    shutil.rmtree(work, ignore_errors=True)  # only ever our own leftovers
    work.mkdir(parents=True)
    try:
        tags = json.loads(t["extra"]) if t["extra"] else None
        song = youtube.download(vid, work, tags=tags)
        if pl.mode == "beets":
            on_album = singles.album_copy(cfg, song.file, song.title)
            if on_album:
                return "duplicate", on_album
            path = beets.add(song.file, vid, song.title)
            if path is None:
                return "duplicate", None
        else:
            path = place(song.file, pl.folder, t["title"], vid,
                         before=lambda dest: store.set_path(pl.name, vid, dest))
        if not path.is_file() or path.stat().st_size == 0:
            raise LibraryError(f"file is not where it should be: {path}")
        return "done", path
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _existing(path):
    return Path(path) if path and Path(path).is_file() else None


def adopt(cfg, store, youtube, missing):
    """Take over from the old setup: treat today's playlists as already handled, except `missing`.

    Ids in `missing` that have since left the playlists are simply not wanted any more.
    """
    lists = {pl.name: youtube.playlist(pl.url) for pl in cfg.playlists}
    for name, songs in lists.items():
        store.add(name, [s for s in songs if s[0] in missing])
        store.add(name, [s for s in songs if s[0] not in missing], state="adopted")
    store.put("adopted", True)
    return {name: len(songs) for name, songs in lists.items()}
