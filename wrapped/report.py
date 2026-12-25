"""Read history.db and write the HTML page for one year."""
import os
import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from . import art, genres, history, names, render, source, stats


class NoData(Exception):
    pass


def load(db, year):
    rows = [dict(r) for r in db.execute("SELECT * FROM plays WHERE started < ?", (f"{year + 1}",))]
    snapshots = defaultdict(list)
    # Only the first snapshot, the last before the year and the last of the year are needed.
    days = db.execute(
        "SELECT min(day) FROM snapshots UNION SELECT max(day) FROM snapshots WHERE day < ? "
        "UNION SELECT max(day) FROM snapshots WHERE day <= ?", (f"{year}", f"{year}-12-31")).fetchall()
    for (day,) in days:
        if day:
            snapshots[day] = [dict(r) for r in db.execute("SELECT * FROM snapshots WHERE day=?", (day,))]
    return leave_out(db, rows, dict(snapshots))


def top_songs(paths, year):
    """The files of the year's top songs that still exist, best first."""
    with closing(history.connect(paths.history)) as db:
        computed = stats.compute(year, *load(db, year))
    found = [next((p for p in song["paths"] if os.path.isfile(p)), None) for song in (computed or {"songs": []})["songs"]]
    return [p for p in found if p]


def leave_out(db, rows, snapshots):
    """Drop the plays marked with `ignore`, also from Jellyfin's lifetime counts. Nothing is deleted."""
    marks = [(r["first"], r["last"], names.fold(r["title"])) for r in db.execute("SELECT * FROM ignored")]
    if not marks:
        return rows, snapshots

    def key(row):
        return names.song_key(*names.resolve(row["artist"], row["album_artist"], row["title"], row["path"]))
    keep, dropped = [], []
    for row in rows:
        hit = any(a <= row["started"] <= b and key(row)[1] == title for a, b, title in marks)
        (dropped if hit else keep).append(row)
    for day, songs in snapshots.items():
        # Jellyfin counts a play about when it ends, so only finished days can be compared.
        extra = Counter(key(r) for r in dropped if r["started"][:10] < day)
        for song in sorted(songs, key=lambda s: -(s["plays"] or 0)):
            take = min(extra[key(song)], song["plays"] or 0) if extra else 0
            if take:
                song["plays"] -= take
                extra[key(song)] -= take
    return keep, snapshots


def ignore(paths, first, last, title):
    """Mark every play of one song between two times. Returns how many plays that is."""
    first, last = first.replace("T", " "), last.replace("T", " ")
    with closing(history.connect(paths.history)) as db:
        db.execute("INSERT OR IGNORE INTO ignored VALUES (?,?,?)", (first, last, title))
        rows = [dict(r) for r in db.execute("SELECT * FROM plays")]
        return len(rows) - len(leave_out(db, rows, {})[0])


def build(paths, year, out=None, lookup_genres=True, web=False):
    """Returns the path written."""
    if not paths.history.is_file():
        raise NoData("no history yet: run `collect` first")
    with closing(history.connect(paths.history)) as db:
        rows, snapshots = load(db, year)
        computed = stats.compute(year, rows, snapshots)
        if not computed:
            raise NoData(f"no streams recorded for {year}")
        try:
            library = source.read_library(paths.library_db)
        except source.SourceError:
            library = None   # covers then come only from the stored file paths
        covers = art.Covers(library, paths.metadata)
        found = genres.breakdown(db, computed["artist_counts"]) if lookup_genres else None
        gaps = [g for g in history.get_meta(db, "gaps", "").split(",") if g]
        html = render.page(computed, covers, found, gaps, history.get_meta(db, "library_since"), web)

    out = Path(out) if out else paths.reports / f"{year}.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=out.parent, suffix=".tmp")   # mode 0600
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(html)
        os.replace(temporary, out)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return out
