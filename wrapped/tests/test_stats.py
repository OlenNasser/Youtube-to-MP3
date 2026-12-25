import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from wrapped import auto, film, genres, history, names, report, stats
from wrapped.paths import Paths


def row(started, title="Alpha", artist="Nobody", duration=100, length=200, album="Blank", resolved=1):
    return {"started": started, "user_id": "u1", "title": title, "artist": artist,
            "album_artist": artist, "album": album, "duration": duration, "length": length,
            "path": "", "resolved": resolved}


def snapshot(title, plays, artist="Nobody"):
    return {"title": title, "artist": artist, "album_artist": artist, "path": "", "plays": plays}


class IgnoreTest(unittest.TestCase):
    def test_a_loop_is_left_out_everywhere_but_not_deleted(self):
        with tempfile.TemporaryDirectory() as folder:
            paths = Paths(state=Path(folder))
            db = history.connect(paths.history)
            self.addCleanup(db.close)
            times = ["2026-10-10 09:00:00", "2026-10-11 23:00:00", "2026-10-12 03:00:00", "2026-10-13 09:00:00"]
            for title in ("Loop", "Other"):
                for t in times:
                    db.execute("INSERT INTO plays (started,user_id,item_id,duration,title,artist,resolved)"
                               " VALUES (?,'u',?,100,?,'A',1)", (t, title, title))
                db.execute("INSERT INTO snapshots (day,song_key,title,artist,plays) VALUES ('2026-10-20',?,?,'A',9)",
                           (title, title))
            self.assertEqual(report.ignore(paths, "2026-10-11 20:00", "2026-10-12 12:00", "loop"), 2)
            rows, snapshots = report.load(db, 2026)
            self.assertEqual([r["started"] for r in rows if r["title"] == "Loop"], [times[0], times[3]])
            self.assertEqual(sum(r["title"] == "Other" for r in rows), 4)
            self.assertEqual({s["title"]: s["plays"] for s in snapshots["2026-10-20"]}, {"Loop": 7, "Other": 9})
            self.assertEqual(db.execute("SELECT count(*) FROM plays").fetchone()[0], 8)


class AutoTest(unittest.TestCase):
    def test_builds_by_itself_every_december_and_once_more_in_january(self):
        import os
        with tempfile.TemporaryDirectory() as folder:
            paths = Paths(jellyfin=Path(folder) / "none", state=Path(folder))
            db = history.connect(paths.history)
            self.addCleanup(db.close)
            at = lambda *when: datetime(*when).timestamp()
            for year in (2027, 2028):
                for day in range(1, 29):
                    for title in "ABC":
                        db.execute("INSERT INTO plays (started,user_id,item_id,duration,title,artist,resolved)"
                                   " VALUES (?,'u',?,100,?,'X',1)", (f"{year}-06-{day:02} 10:00:00", title, title))

            def run(*when):
                built = auto.run(paths, at(*when), lookup_genres=False)
                if built:
                    os.utime(built, (at(*when), at(*when)))
                return built and built.name
            for year in (2027, 2028):
                self.assertIsNone(run(year, 11, 30, 23))
                self.assertEqual(run(year, 12, 1, 0, 5), f"{year}.html")
                self.assertIsNone(run(year, 12, 1, 0, 15), "not every ten minutes")
                self.assertEqual(run(year, 12, 31, 12), f"{year}.html")
                self.assertEqual(run(year + 1, 1, 1, 0, 5), f"{year}.html", "with the last hours of December")
                self.assertIsNone(run(year + 1, 1, 1, 0, 15))
                self.assertIsNone(run(year + 1, 1, 20))
                self.assertIsNone(run(year + 1, 7, 1))


    def test_video_is_made_yearly_and_refreshed_weekly(self):
        import os
        with tempfile.TemporaryDirectory() as folder:
            paths, out = Paths(jellyfin=Path(folder) / "none", state=Path(folder)), Path(folder) / "videos"
            db = history.connect(paths.history)
            self.addCleanup(db.close)
            db.execute("INSERT INTO plays (started,user_id,item_id,duration,title,artist,resolved)"
                       " VALUES ('2027-06-01 10:00:00','u','a',100,'A','X',1)")

            def make(page, songs, target, title):
                target.parent.mkdir(exist_ok=True)
                target.write_text(title)
                return target

            def run(*when):
                now = datetime(*when).timestamp()
                with mock.patch.object(auto.film, "make", make):
                    built = auto.run_video(paths, now, out, lookup_genres=False)
                if built:
                    os.utime(built, (now, now))
                return built and built.name
            self.assertIsNone(run(2027, 11, 30))
            self.assertEqual(run(2027, 12, 1), "Wrapped 2027.mp4")
            self.assertIsNone(run(2027, 12, 7))
            self.assertEqual(run(2027, 12, 8), "Wrapped 2027.mp4")
            self.assertIsNone(run(2027, 12, 14))
            self.assertEqual(run(2028, 1, 1), "Wrapped 2027.mp4")
            self.assertIsNone(run(2028, 1, 9))


@unittest.skipUnless(shutil.which("google-chrome") and shutil.which("ffmpeg"), "needs Chrome and ffmpeg")
class FilmTest(unittest.TestCase):
    def test_a_real_short_video(self):
        with tempfile.TemporaryDirectory() as folder:
            page = Path(folder) / "page.html"
            page.write_text("<!doctype html><body style='background:red'><script>window.film={lengths:[300,200],"
                            "show(){},at(){},spins:()=>false}</script>")
            out = film.make(page, ["/gone.m4a"], Path(folder) / "new folder" / "Wrapped 2027.mp4", "Wrapped 2027")
            self.assertEqual({p.name for p in out.parent.iterdir()}, {"Wrapped 2027.mp4", "Wrapped 2027.jpg"})
            facts = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height:format=duration",
                                    "-of", "csv=p=0", str(out)], capture_output=True, text=True).stdout.split()
            self.assertEqual(facts[0], "1080,1920")
            self.assertAlmostEqual(float(facts[1]), 0.5, delta=0.05)

    def test_missing_chrome_is_explained(self):
        with mock.patch.object(film, "CHROMES", ("no-such-browser",)), tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(film.FilmError, "not installed"):
                film.make(Path(folder) / "p.html", [], Path(folder) / "v.mp4", "x")


class StatsTest(unittest.TestCase):
    def test_durations_are_clamped(self):
        plays = stats.prepare([row("2026-10-01 10:00:00", duration=9734),
                               row("2026-10-02 10:00:00", duration=-2147483648),
                               row("2026-10-03 10:00:00", duration=9000, length=None, title="Lost")])
        self.assertEqual([p.seconds for p in plays], [200, 0, stats.UNKNOWN_LENGTH_CAP])

    def test_a_stream_counts_from_thirty_seconds(self):
        s = stats.compute(2026, [row("2026-10-01 10:00:00", duration=29),
                                 row("2026-10-01 11:00:00", duration=30)])
        self.assertEqual((s["streams"], s["starts"], s["seconds"]), (1, 2, 59))

    def test_years_split_at_local_midnight(self):
        rows = [row("2026-12-31 23:59:59.9999999"), row("2027-01-01 00:00:00.0000000")]
        self.assertEqual(stats.compute(2026, rows)["streams"], 1)
        self.assertEqual(stats.compute(2027, rows)["start"], "2027-01-01")
        self.assertIsNone(stats.compute(2025, rows))

    def test_songs_are_counted_by_name_not_id(self):
        s = stats.compute(2026, [
            row("2026-10-01 10:00:00", "Alpha", "Ye"),
            row("2026-10-02 10:00:00", "Alpha (Official Video)", "Kanye West feat. Guest"),
            row("2026-10-03 10:00:00", "Kanye West - Alpha", "")])
        self.assertEqual((s["unique_songs"], s["unique_artists"]), (1, 1))

    def test_streak(self):
        self.assertEqual(stats.streak(["2026-12-30", "2026-12-31", "2027-01-01", "2027-01-05"])[0], 3)

    def test_discovery_needs_no_earlier_play_in_lifetime_counts(self):
        rows = [row(f"2026-10-0{d} 1{n}:00:00", title) for d in (2, 3, 4)
                for n, title in enumerate(("Fresh", "Old"))]
        snapshots = {"2026-12-24": [snapshot("Fresh", 3), snapshot("Old", 40)]}
        found = stats.compute(2026, rows, snapshots)["discoveries"]
        self.assertEqual([x["title"] for x in found], ["Fresh"])

    def test_names(self):
        self.assertEqual(names.parse_item_name("A - B (Live) (T R A P)"), ("A", "B (Live)", "T R A P"))
        self.assertEqual(names.parse_item_name("Not Known - XTCY (Not Known)"), ("", "XTCY", ""))
        self.assertEqual(names.resolve("", "", "Material Girl", "/x/music/The Weeknd/Mix/a.m4a"),
                         ("The Weeknd", "Material Girl"))
        self.assertEqual(names.primary_artist("Earth, Wind & Fire"), "Earth, Wind & Fire")

    def test_genre_slide_needs_enough_coverage(self):
        def fetch(artist):
            tag = {"A": "pop", "B": "rock"}.get(artist)
            tags = [{"name": tag, "count": 1}] if tag else []
            return {"artists": [{"name": artist, "score": 100, "tags": tags}]}

        with tempfile.TemporaryDirectory() as folder:
            db = history.connect(Path(folder) / "h.db")
            self.addCleanup(db.close)
            found = genres.breakdown(db, [("A", 6), ("B", 4)], fetch, pause=0)
            self.assertEqual([g for g, _ in found], ["Pop", "Rock"])
            self.assertIsNone(genres.breakdown(db, [("A", 1), ("Z", 9)], fetch, pause=0))

            def offline(artist):
                raise OSError("no network")
            self.assertIsNone(genres.breakdown(db, [("Q", 5)], offline, pause=0))
            self.assertIsNone(db.execute("SELECT 1 FROM genres WHERE artist='Q'").fetchone())
            self.assertEqual(json.loads(db.execute(
                "SELECT genres FROM genres WHERE artist='A'").fetchone()[0]), ["Pop"])

    def test_auto_is_idle_outside_the_year_end(self):
        with tempfile.TemporaryDirectory() as folder:
            paths = Paths(state=Path(folder))
            at = lambda *d: datetime(*d).timestamp()
            self.assertIsNone(auto.due(paths, at(2027, 6, 1)))
            self.assertIsNone(auto.due(paths, at(2027, 11, 30, 23)))
            self.assertEqual(auto.due(paths, at(2027, 12, 1)), 2027)
            self.assertEqual(auto.due(paths, at(2028, 1, 1)), 2027)


if __name__ == "__main__":
    unittest.main()
