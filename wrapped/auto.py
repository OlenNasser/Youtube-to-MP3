"""The year-end job: idle until December, then keeps that year's page fresh."""
from datetime import datetime

from . import report

REFRESH_SECONDS = 20 * 3600


def due(paths, now):
    """The year whose page should be (re)built now, or None."""
    today = datetime.fromtimestamp(now)
    if today.month == 12:
        year = today.year
        page = paths.reports / f"{year}.html"
        if not page.exists() or now - page.stat().st_mtime >= REFRESH_SECONDS:
            return year
    elif today.month == 1:
        # one last build so the final days of December are included
        year = today.year - 1
        page = paths.reports / f"{year}.html"
        if not page.exists() or page.stat().st_mtime < datetime(today.year, 1, 1).timestamp():
            return year
    return None


def run(paths, now, lookup_genres=True):
    year = due(paths, now)
    if year is None:
        return None
    try:
        return report.build(paths, year, lookup_genres=lookup_genres)
    except report.NoData:
        return None
