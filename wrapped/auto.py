"""The year-end job: idle until December, then keeps that year's page fresh."""
from datetime import datetime

from . import film, report

REFRESH_SECONDS = 20 * 3600
VIDEO_REFRESH_SECONDS = 7 * 86400


def due(paths, now):
    """The year whose page should be (re)built now, or None."""
    return _due(now, lambda year: paths.reports / f"{year}.html", REFRESH_SECONDS)


def _due(now, file, refresh):
    today = datetime.fromtimestamp(now)
    if today.month == 12:
        year = today.year
        page = file(year)
        if not page.exists() or now - page.stat().st_mtime >= refresh:
            return year
    elif today.month == 1:
        # one last build so the final days of December are included
        year = today.year - 1
        page = file(year)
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


def run_video(paths, now, folder, lookup_genres=True):
    """The same as a video in a Jellyfin folder: on 1 December, then weekly, and once in January."""
    year = _due(now, lambda y: folder / f"Wrapped {y}.mp4", VIDEO_REFRESH_SECONDS)
    if year is None:
        return None
    try:
        return video(paths, year, folder, lookup_genres)
    except report.NoData:
        return None


def video(paths, year, folder, lookup_genres=True):
    page = report.build(paths, year, lookup_genres=lookup_genres)
    return film.make(page, report.top_songs(paths, year), folder / f"Wrapped {year}.mp4", f"Wrapped {year}")
