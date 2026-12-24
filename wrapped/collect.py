"""Copy new plays and a daily snapshot of lifetime counts into history.db.

Everything is read first and written in one transaction, so an interrupted or
failed run leaves history.db exactly as it was.
"""
import time
from datetime import datetime

from . import history, names, source

RETENTION_DAYS = 90


def _normal_time(text):
    """The plugin trims trailing zeros from fractions; pad so keys always match."""
    text = str(text).replace("T", " ").rstrip("Z")
    head, _, fraction = text.partition(".")
    datetime.strptime(head, "%Y-%m-%d %H:%M:%S")
    return f"{head}.{fraction:0<7.7}"


def _describe(row, library):
    item = library.items.get(row["ItemId"]) if library else None
    if item:
        ticks = item["RunTimeTicks"]
        return (item["Name"], item["Artists"], item["AlbumArtists"], item["Album"],
                ticks / 1e7 if ticks else None, item["Path"], item["ProductionYear"], 1)
    artist, title, album = names.parse_item_name(row["ItemName"])
    return (title, artist, "", album, None, None, None, 0)


def _duration(value):
    return max(0, int(value or 0))


def _plan(db, rows):
    """Which source rows are new or unresolved, and which have only grown."""
    have = {(r[0], r[1], r[2]): (r[3], r[4]) for r in db.execute(
        "SELECT started,user_id,item_id,duration,resolved FROM plays")}
    lookup, grown, bad = [], [], 0
    for row in rows:
        try:
            key = (_normal_time(row["DateCreated"]), row["UserId"] or "", row["ItemId"] or "")
            duration = _duration(row["PlayDuration"])
        except (ValueError, TypeError) as error:
            bad += 1  # one damaged row must not stop the rest from being saved
            if bad == len(rows):
                raise source.SourceError(f"unexpected value in PlaybackActivity: {error}") from error
            continue
        old = have.get(key)
        if old is None or not old[1]:
            lookup.append((key, duration, row))
        if old is not None and duration > old[0]:
            grown.append((duration, *key))
    return lookup, grown


def _write_plays(db, lookup, grown, library):
    added = 0
    for key, duration, row in lookup:
        described = _describe(row, library)
        added += db.execute(
            "INSERT OR IGNORE INTO plays VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (*key, duration, row["ItemName"], row["ClientName"], row["DeviceName"],
             row["PlaybackMethod"], *described)).rowcount
        if described[-1]:
            db.execute(
                "UPDATE plays SET title=?,artist=?,album_artist=?,album=?,length=?,path=?,"
                "released=?,resolved=? WHERE started=? AND user_id=? AND item_id=? AND resolved=0",
                (*described, *key))
    db.executemany(
        "UPDATE plays SET duration=? WHERE started=? AND user_id=? AND item_id=?", grown)
    return added


def _write_snapshot(db, day, library):
    if db.execute("SELECT 1 FROM snapshots WHERE day=? LIMIT 1", (day,)).fetchone():
        return
    _, songs = library.lifetime()
    db.executemany(
        "INSERT OR IGNORE INTO snapshots VALUES (:day,:song_key,:title,:artist,:album_artist,"
        ":album,:path,:plays,:favorite,:last_played)", [{"day": day, **s} for s in songs])
    if library.first_added:
        old = history.get_meta(db, "library_since")
        history.set_meta(db, "library_since", min(filter(None, [old, library.first_added[:10]])))


def _pending_seeds(db, paths):
    for plays in sorted(paths.seed.glob("playback_reporting-*.db")):
        tag = plays.stem.removeprefix("playback_reporting-")
        if not history.get_meta(db, f"seed:{tag}"):
            yield tag, plays, paths.seed / f"library-{tag}.db"


def _import_seeds(db, paths):
    added = 0
    for tag, plays_path, library_path in list(_pending_seeds(db, paths)):
        rows = source.read_plays(plays_path)
        library = source.read_library(library_path, "items", "userdatas")
        db.execute("BEGIN IMMEDIATE")
        try:
            added += _write_plays(db, *_plan(db, rows), library)
            _write_snapshot(db, tag[:10], library)
            history.set_meta(db, f"seed:{tag}", "imported")
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return added


def _signature(path):
    parts = []
    for p in (path, path.with_name(path.name + "-wal")):
        try:
            stat = p.stat()
            parts.append(f"{stat.st_mtime_ns}:{stat.st_size}")
        except FileNotFoundError:
            parts.append("-")
    return "|".join(parts)


def collect(paths, now=None):
    """Returns {"added", "updated", "skipped", "gap"}. Raises SourceError."""
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    db = history.connect(paths.history)
    try:
        result = {"added": _import_seeds(db, paths), "updated": 0, "skipped": False, "gap": None}
        for path in (paths.playback_db, paths.library_db):
            if not path.is_file():
                raise source.SourceError(f"missing database: {path}")
        signature = _signature(paths.playback_db)
        have_today = db.execute("SELECT 1 FROM snapshots WHERE day=? LIMIT 1", (today,)).fetchone()
        last = float(history.get_meta(db, "last_success", 0))
        if have_today and signature == history.get_meta(db, "signature"):
            # Unchanged source means nothing to lose, so the collection clock still advances.
            if now - last > 3600:
                history.set_meta(db, "last_success", now)
            result["skipped"] = True
            return result

        rows = source.read_plays(paths.playback_db)
        lookup, _ = _plan(db, rows)
        library = None
        if lookup or not have_today:
            library = source.read_library(paths.library_db)

        db.execute("BEGIN IMMEDIATE")
        try:
            lookup, grown = _plan(db, rows)
            result["added"] += _write_plays(db, lookup, grown, library)
            result["updated"] = len(grown)
            if not have_today:
                _write_snapshot(db, today, library)
            if last and now - last > RETENTION_DAYS * 86400:
                gap = "{}..{}".format(
                    datetime.fromtimestamp(last).strftime("%Y-%m-%d"),
                    datetime.fromtimestamp(now - RETENTION_DAYS * 86400).strftime("%Y-%m-%d"))
                gaps = history.get_meta(db, "gaps", "")
                history.set_meta(db, "gaps", f"{gaps},{gap}".strip(","))
                result["gap"] = gap
            history.set_meta(db, "signature", signature)
            history.set_meta(db, "last_success", now)
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        return result
    finally:
        db.close()
