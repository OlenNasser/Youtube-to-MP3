import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime

from jellysync.jellyfin import PARKED
from wrapped import art, collect, report, source, stats

from .fakes import Server, guid, old_library

NOW = datetime(2026, 10, 5, 12).timestamp()
DAY = 86400


class CollectTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.server = Server(folder.name)
        self.paths = self.server.paths
        self.server.song(1, "Alpha", seconds=200, count=7)

    def plays(self):
        with closing(sqlite3.connect(self.paths.history)) as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute("SELECT * FROM plays ORDER BY started")]

    def test_repeated_runs_never_duplicate(self):
        self.server.play("2026-10-01 10:00:00.5", 1, 100)
        self.assertEqual(collect.collect(self.paths, NOW)["added"], 1)
        self.assertTrue(collect.collect(self.paths, NOW + 600)["skipped"])
        # the same moment written with more digits is the same play
        self.server.run(self.paths.playback_db,
                        "UPDATE PlaybackActivity SET DateCreated='2026-10-01 10:00:00.5000000'")
        self.assertEqual(collect.collect(self.paths, NOW + 1200)["added"], 0)
        self.assertEqual(len(self.plays()), 1)

    def test_growing_row_is_refreshed_and_never_shrinks(self):
        self.server.play("2026-10-01 10:00:00", 1, 5)
        collect.collect(self.paths, NOW)
        for seconds, expected in ((150, 150), (-2147483648, 150), (20, 150)):
            self.server.run(self.paths.playback_db, "UPDATE PlaybackActivity SET PlayDuration=?",
                            (seconds,))
            collect.collect(self.paths, NOW + 600)
            self.assertEqual(self.plays()[0]["duration"], expected)

    def test_rows_deleted_by_the_plugin_are_kept_and_a_long_outage_is_recorded(self):
        self.server.play("2026-10-01 10:00:00", 1, 100)
        collect.collect(self.paths, NOW)
        self.server.run(self.paths.playback_db, "DELETE FROM PlaybackActivity")
        self.server.play("2027-04-01 10:00:00", 1, 100)
        result = collect.collect(self.paths, NOW + 180 * DAY)
        self.assertEqual(len(self.plays()), 2)
        self.assertTrue(result["gap"].startswith("2026-10-05.."))

    def test_no_gap_when_collection_kept_running(self):
        self.server.play("2026-10-01 10:00:00", 1, 100)
        for week in range(20):
            self.assertIsNone(collect.collect(self.paths, NOW + week * 7 * DAY)["gap"])

    def test_moved_item_keeps_its_details(self):
        self.server.play("2026-10-01 10:00:00", 1, 100)
        collect.collect(self.paths, NOW)
        self.server.remove_song(1)
        self.server.song(2, "Alpha", seconds=200)
        self.server.play("2026-10-02 10:00:00", 2, 100)
        collect.collect(self.paths, NOW + DAY)
        computed = stats.compute(2026, self.plays())
        self.assertEqual(computed["unique_songs"], 1)
        self.assertEqual(computed["songs"][0]["plays"], 2)

    def test_missing_item_falls_back_to_the_name_and_is_resolved_later(self):
        self.server.play("2026-10-01 10:00:00", 9, 100, "Some One - A Song (Not Known)")
        collect.collect(self.paths, NOW)
        row = self.plays()[0]
        self.assertEqual((row["artist"], row["title"], row["album"], row["resolved"]),
                         ("Some One", "A Song", "", 0))
        self.server.song(9, "A Song", artist="Some One")
        self.server.run(self.paths.playback_db, "UPDATE PlaybackActivity SET PlayDuration=120")
        collect.collect(self.paths, NOW + 600)
        self.assertEqual(self.plays()[0]["resolved"], 1)

    def test_other_media_is_ignored(self):
        self.server.play("2026-10-01 10:00:00", 1, 100, kind="Episode")
        self.assertEqual(collect.collect(self.paths, NOW)["added"], 0)

    def test_lifetime_counts_are_not_doubled_and_are_kept_per_day(self):
        collect.collect(self.paths, NOW)
        collect.collect(self.paths, NOW + 600)
        collect.collect(self.paths, NOW + DAY)
        with closing(sqlite3.connect(self.paths.history)) as db:
            self.assertEqual(db.execute("SELECT day, plays FROM snapshots ORDER BY day").fetchall(),
                             [("2026-10-05", 7), ("2026-10-06", 7)])

    def test_seed_is_imported_once_and_left_alone(self):
        self.paths.seed.mkdir(parents=True)
        self.server.play("2026-07-01 10:00:00", 1, 100)
        seed = self.paths.seed / "playback_reporting-2026-10-01.db"
        seed.write_bytes(self.paths.playback_db.read_bytes())
        old_library(self.paths.seed / "library-2026-10-01.db", 1, "Alpha", 4)
        before = seed.read_bytes()
        self.server.run(self.paths.playback_db, "DELETE FROM PlaybackActivity")
        self.assertEqual(collect.collect(self.paths, NOW)["added"], 1)
        self.assertEqual(collect.collect(self.paths, NOW + 600)["added"], 0)
        self.assertEqual(seed.read_bytes(), before)
        self.assertEqual((self.plays()[0]["title"], self.plays()[0]["resolved"]), ("Alpha", 1))
        with closing(sqlite3.connect(self.paths.history)) as db:
            self.assertEqual(db.execute("SELECT day, plays FROM snapshots ORDER BY day").fetchall(),
                             [("2026-10-01", 4), ("2026-10-05", 7)])

    def test_counts_and_favourites_the_upgrade_parked_are_still_found(self):
        self.server.song(5, "Parked")
        self.server.count(PARKED, guid(5).lower(), 6, favorite=1)
        self.server.count(PARKED, "a song that is gone", 9)
        _, songs = source.read_library(self.paths.library_db).lifetime()
        self.assertEqual({s["title"]: (s["plays"], s["favorite"]) for s in songs}, {"Alpha": (7, 0), "Parked": (6, 1)})

    def test_cover_of_an_artist_is_found(self):
        self.server.run(self.paths.library_db, "INSERT INTO BaseItems (Id, Type, Name) VALUES"
                        " ('0F0F0F0F-0000-0000-0000-000000000000','MediaBrowser.Controller.Entities.Audio.MusicArtist','Nobody')")
        self.server.run(self.paths.library_db, "INSERT INTO BaseItemImageInfos VALUES"
                        " ('0F0F0F0F-0000-0000-0000-000000000000', 0, '%MetadataPath%/a.jpg')")
        covers = art.Covers(source.read_library(self.paths.library_db), "/meta")
        self.assertEqual(covers._cached_image(covers.artists["nobody"]), "/meta/a.jpg")

    def assert_failure_leaves_history_alone(self, break_it):
        self.server.play("2026-10-01 10:00:00", 1, 100)
        collect.collect(self.paths, NOW)
        before = self.plays()
        break_it()
        with self.assertRaises(source.SourceError):
            collect.collect(self.paths, NOW + DAY)
        self.assertEqual(self.plays(), before)

    def test_missing_database(self):
        self.assert_failure_leaves_history_alone(self.paths.playback_db.unlink)

    def test_missing_library(self):
        self.assert_failure_leaves_history_alone(self.paths.library_db.unlink)

    def test_changed_shape(self):
        self.assert_failure_leaves_history_alone(lambda: self.server.run(
            self.paths.playback_db,
            "ALTER TABLE PlaybackActivity RENAME COLUMN PlayDuration TO Seconds"))

    def test_one_damaged_row_does_not_block_the_others(self):
        self.server.play("not a date", 1, 100)
        self.server.play("2026-10-02 10:00:00", 1, 100)
        self.assertEqual(collect.collect(self.paths, NOW)["added"], 1)

    def test_unreadable_times_everywhere_are_reported(self):
        self.assert_failure_leaves_history_alone(
            lambda: self.server.run(self.paths.playback_db, "UPDATE PlaybackActivity SET DateCreated='?'"))

    def test_changed_library(self):
        self.assert_failure_leaves_history_alone(lambda: self.server.run(
            self.paths.library_db, "ALTER TABLE UserData RENAME COLUMN PlayCount TO Plays"))

    def test_locked_database(self):
        def lock():
            db = sqlite3.connect(self.paths.playback_db, isolation_level=None)
            self.addCleanup(db.close)
            db.execute("CREATE TABLE touched (x)")
            db.execute("BEGIN EXCLUSIVE")
        original = sqlite3.connect
        source.sqlite3.connect = lambda *a, **k: original(*a, **{**k, "timeout": 0.05} if k.get("uri") else k)
        self.addCleanup(setattr, source.sqlite3, "connect", original)
        self.assert_failure_leaves_history_alone(lock)

    def test_report_is_self_contained_and_escapes_tags(self):
        self.server.song(3, "<script>bad()</script>", artist="A & B")
        for day in range(1, 29):
            for n in (1, 3):
                self.server.play(f"2026-10-{day:02} 1{n}:00:00", n, 90)
        collect.collect(self.paths, NOW)
        page = report.build(self.paths, 2026, lookup_genres=False).read_text()
        self.assertNotIn("<script>bad", page)
        self.assertNotRegex(page, r"""(src|href)=["']?https?:|url\(\s*["']?http|@import""")
        self.assertIn('data-name="summary"', page)
        self.assertNotIn('data-name="genres"', page)
        self.assertNotIn("Spotify", page)
        with self.assertRaises(report.NoData):
            report.build(self.paths, 2024, lookup_genres=False)


if __name__ == "__main__":
    unittest.main()
