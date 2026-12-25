"""Command line. Run `jellysync --help`."""

import argparse
import shutil
import signal
import sqlite3
import sys
import time
from pathlib import Path

from . import albums, config, engine, health, lyrics, mirror, runtime
from .library import Beets, LibraryError, place
from .proc import run
from .store import Store
from .youtube import YouTube, YouTubeError

WRAPPED = config.ROOT / "wrapped" / "run.sh"


def log(message):
    print(message, flush=True)


def cmd_sync(cfg, store, args):
    with engine.lock(cfg, "sync"):
        try:
            engine.sync(cfg, store, log)
        finally:
            _lyrics(cfg, store)
            _history(cfg, store)
            health.report(cfg, store, log)
    return 0  # problems with single songs are tracked in the store, not as a crash


def _lyrics(cfg, store):
    """Nice to have: nothing here may disturb the music."""
    if cfg.lyrics and cfg.jellyfin_db:
        try:
            lyrics.fetch_missing(cfg, store, log)
        except (OSError, sqlite3.Error, ValueError) as e:
            log(f"lyrics: skipped this time: {e}")


def _history(cfg, store):
    """Save listening history before Jellyfin's plugin drops it, and build the yearly recap."""
    if not (cfg.history and cfg.jellyfin_db):
        return
    recap = ["auto", *(["--video", cfg.recap_dir] if cfg.recap_dir else [])]
    for part, command, limit in (("history", ["collect"], 120), ("recap", recap, 900)):
        r = run([WRAPPED, *command], timeout=limit)
        if r.ok:
            store.ok(part)
        else:
            store.bad(part, r.last_error())
            log(f"{part}: failed, will retry: {r.last_error()}")
            return


def cmd_mirror(cfg, store, args):
    if not cfg.mirror:
        log("mirror: not configured")
        return 0
    with engine.lock(cfg, "mirror"):
        try:
            mirror.mirror(cfg, log)
            store.ok("mirror")
        except mirror.MirrorError as e:
            store.bad("mirror", str(e))
            log(f"mirror: failed, will retry: {e}")
        health.report(cfg, store, log)
    return 0


def cmd_update(cfg, store, args):
    with engine.lock(cfg, "sync"):  # never swap tools under a running sync
        if args.rollback:
            runtime.rollback(cfg, log)
            return 0
        if not args.force and not runtime.due(store):
            log("update: not needed yet")
            return 0
        try:
            runtime.update(cfg, store, log, args.pip)
            store.ok("update")
        except YouTubeError as e:
            store.bad("update", str(e))
            log(f"update: kept the current version: {e}")
            return 1 if args.force else 0
        finally:
            health.report(cfg, store, log)
    return 0


def cmd_adopt(cfg, store, args):
    with engine.lock(cfg, "sync"):
        if store.get("adopted"):
            log("already adopted; nothing to do")
            return 0
        for name, n in engine.adopt(cfg, store, YouTube(cfg.runtime), set(args.missing)).items():
            log(f"{name}: {n} songs on the playlist")
        log(f"{len(store.wanted())} song(s) will be fetched by the next sync")
    return 0


def cmd_retry(cfg, store, args):
    log(f"{store.retry_now()} song(s) will be tried again on the next sync")
    return 0


def cmd_get(cfg, store, args):
    """One-off download, like the original program."""
    url, video, to = args.url, args.video, args.to
    if not url:
        url = input("URL of the video or playlist: ").strip()
        video = input("Audio only? (Y/n): ").strip().lower() == "n"
        to = input("Folder to save in (Enter = Jellyfin music library): ").strip() or None
    if "OLAK5uy_" in url and not to and not video:
        args.url = url
        return cmd_album(cfg, store, args)
    if video and not to:
        log("a video needs a folder: --to FOLDER")
        return 2
    yt = YouTube(cfg.runtime)
    songs = yt.playlist(url) if "list=" in url and "v=" not in url else [(_video_id(url), None)]
    failed = 0
    work = cfg.work_dir / "get"
    with engine.lock(cfg, "sync"):
        for i, (vid, _) in enumerate(songs, 1):
            shutil.rmtree(work, ignore_errors=True)
            work.mkdir(parents=True)
            try:
                song = yt.download(vid, work, video)
                if to:
                    name = song.title if song.artist == "Unknown Artist" else f"{song.artist} - {song.title}"
                    dest = _copy_place(song.file, Path(to).expanduser().absolute(), name, vid)
                else:
                    beets = Beets(cfg)
                    dest = beets.find(vid) or beets.add(song.file, vid, song.title) or "already in the library"
                log(f"[{i}/{len(songs)}] {song.artist} - {song.title}: {dest}")
            except (YouTubeError, LibraryError, OSError) as e:
                failed += 1
                log(f"[{i}/{len(songs)}] {vid}: failed: {e}")
            finally:
                shutil.rmtree(work, ignore_errors=True)
    return 1 if failed else 0


def cmd_album(cfg, store, args):
    """Queue a whole album, then fetch it right away if no sync is busy."""
    yt = YouTube(cfg.runtime)
    info = albums.from_link(yt, args.url)
    albums.request(cfg, store, info, log)
    try:
        with engine.lock(cfg, "sync"):
            engine.fetch_albums(cfg, store, log, yt, Beets(cfg))
    except engine.Busy:
        log("a sync is running; the album will be fetched right after, within 10 minutes")
        return 0
    left = len([t for t in store.wanted() if t["playlist"] == albums.PREFIX + info["id"]])
    log(f"{left} song(s) will be retried later" if left else "album complete")
    return 0


def _copy_place(src, folder, title, vid):
    """The folder may be on another disk: copy next to the target first, then place atomically."""
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / f".{vid}.part{src.suffix}"
    try:
        shutil.copyfile(src, part)
        return place(part, folder, title, vid)
    finally:
        part.unlink(missing_ok=True)


def _video_id(url):
    import re
    m = re.search(r"(?:v=|youtu\.be/|shorts/|^)([\w-]{11})(?:[?&#]|$)", url)
    if not m:
        raise YouTubeError(f"no video found in {url!r}")
    return m[1]


def _ago(t):
    if not t:
        return "never"
    s = max(0, time.time() - t)
    return f"{s / 60:.0f} min ago" if s < 5400 else f"{s / 3600:.0f} h ago" if s < 172800 else f"{s / 86400:.0f} days ago"


def cmd_status(cfg, store, args):
    broken = {h["part"] for h in health.problems(store)}
    for h in store.health():
        state = "PROBLEM" if h["part"] in broken else "retrying" if h["failing_since"] else "ok"
        log(f"{state:9} {h['part']:20} last ok {_ago(h['last_ok'])}"
            + (f"  ({h['last_error']})" if h["last_error"] else ""))
    for pl in cfg.playlists:
        log(f"{pl.name}: " + (", ".join(f"{n} {s}" for s, n in sorted(store.counts(pl.name).items())) or "nothing yet"))
    for a in store.albums():
        n = store.counts(albums.PREFIX + a["id"])
        ready, total = n.get("done", 0) + n.get("duplicate", 0), sum(n.values())
        log(f"Album {a['info']['artist']} - {a['info']['title']}: {ready} of {total} songs")
    found, tried = store.lyrics_counts()
    if tried:
        log(f"Lyrics: found {found} of the {tried} songs that had none")
    for t in store.wanted():
        log(f"  waiting: {t['title']} [{t['video_id']}] {t['last_error'] or 'not tried yet'}")
    missing = _not_in_jellyfin(cfg, store)
    if missing:
        log(f"{len(missing)} added song(s) not shown by Jellyfin yet: {missing[0]}")
    stale = [h["part"] for h in store.health() if h["part"].startswith("playlist") and time.time() - (h["last_ok"] or 0) > 6 * 3600]
    if stale and not broken:
        log("PROBLEM   sync has not succeeded for over 6 hours; check: systemctl status jellysync.timer")
    return 1 if broken or stale else 0


def _not_in_jellyfin(cfg, store):
    """Read-only look into Jellyfin's own database. Only informational."""
    if not cfg.jellyfin_db or not cfg.jellyfin_db.exists():
        return []
    paths = [r["path"] for r in store.db.execute("SELECT path FROM tracks WHERE state='done' AND path IS NOT NULL")]
    try:
        db = sqlite3.connect(f"file:{cfg.jellyfin_db}?mode=ro", uri=True, timeout=5)
        try:
            return [p for p in paths if not db.execute("SELECT 1 FROM TypedBaseItems WHERE Path=?", (p,)).fetchone()]
        finally:
            db.close()
    except sqlite3.Error:
        return []


def main(argv=None):
    ap = argparse.ArgumentParser(prog="jellysync", description=__import__("jellysync").__doc__)
    ap.add_argument("--config")
    sub = ap.add_subparsers(dest="cmd", required=True)
    add = lambda name, fn, text: (lambda p: (p.set_defaults(fn=fn), p)[1])(sub.add_parser(name, help=text))
    add("status", cmd_status, "is everything working, and what is still waiting?")
    add("sync", cmd_sync, "fetch new playlist songs now")
    add("mirror", cmd_mirror, "copy the music folder to the second server now")
    add("retry", cmd_retry, "try failed songs again on the next sync")
    g = add("get", cmd_get, "download one video or playlist (asks if no URL is given)")
    g.add_argument("url", nargs="?")
    g.add_argument("--video", action="store_true", help="keep the picture, not just the sound")
    g.add_argument("--to", help="folder to save in (default: the Jellyfin music library)")
    b = add("album", cmd_album, "download a whole album from a link to it, or to any song on it")
    b.add_argument("url")
    u = add("update", cmd_update, "update yt-dlp if it is due")
    u.add_argument("--force", action="store_true")
    u.add_argument("--rollback", action="store_true", help="go back to the previous version")
    u.add_argument("--pip", help="pip to use when there is no working environment yet")
    a = add("adopt", cmd_adopt, "first run only: mark today's playlists as already downloaded")
    a.add_argument("--missing", nargs="*", default=[], metavar="ID", help="songs that were never downloaded")
    args = ap.parse_args(argv)

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # lets cleanup code run
    try:
        cfg = config.load(args.config)
        store = Store(cfg.state_dir / "state.db")
        store.keep_only({"disk", "songs", "update", *(["mirror"] if cfg.mirror else []),
                         *(["history", "recap"] if cfg.history and cfg.jellyfin_db else []),
                         *(f"playlist:{p.name}" for p in cfg.playlists)})
    except (config.ConfigError, sqlite3.Error, OSError) as e:
        log(f"error: {e}")
        return 2
    try:
        return args.fn(cfg, store, args)
    except engine.Busy as e:
        log(str(e))
        return 0
    except (RuntimeError, YouTubeError, LibraryError, OSError) as e:
        log(f"error: {e}")
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
