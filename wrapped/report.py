"""Read history.db and write the HTML page for one year."""
import os
import tempfile
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from . import art, genres, history, render, source, stats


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
    return rows, dict(snapshots)


def build(paths, year, out=None, lookup_genres=True):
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
        html = render.page(computed, covers, found, gaps, history.get_meta(db, "library_since"))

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
