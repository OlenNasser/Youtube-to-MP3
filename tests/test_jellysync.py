"""Run with:  python3 -m unittest discover tests

Uses temporary folders only: never the real library, beets database, or network.
"""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from jellysync import albums, config, engine, health, jellyfin, library, lyrics, mirror, proc, runtime, singles, store, youtube  # noqa: E402
from jellysync import __main__ as cli  # noqa: E402
from jellysync.youtube import Blocked, Song, Unavailable, YouTubeError  # noqa: E402

A, B, C, D = ("aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc", "-dddddddddd")


def tone(path, seconds=3, codec="aac"):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency=440:duration={seconds}", "-c:a", codec, str(path)], check=True)


class FakeYouTube:
    def __init__(self, songs):
        self.songs, self.errors, self.downloads, self.list_error = songs, {}, [], None
        self.album_of, self.albums, self.tags = {}, {}, {}

    def music(self, command, vid):
        title, artists, album = self.album_of[vid]
        return {"title": title, "artists": artists, "album": album}

    def album(self, album_id):
        return json.loads(json.dumps(self.albums[album_id]))

    def playlist(self, url, allow_empty=False):
        if self.list_error:
            raise self.list_error
        return [(v, f"Song {v}") for v in self.songs]

    def download(self, vid, folder, video=False, tags=None):
        self.tags[vid] = tags
        self.downloads.append(vid)
        if vid in self.errors:
            (folder / "half.part").write_text("x")
            raise self.errors[vid]
        f = folder / "tagged.m4a"
        f.write_text("music " + vid)
        return Song(f, f"Song {vid}", "Artist")


class FakeBeets:
    def __init__(self, music):
        self.music, self.have, self.duplicates, self.loose = music, {}, set(), []

    def singles(self, folder):
        return [s for s in self.loose if folder in s[1].parents]

    def forget(self, item):
        self.loose = [s for s in self.loose if s[0] != item]

    def find(self, vid):
        return self.have.get(vid)

    def add(self, src, vid, title):
        if vid in self.duplicates:
            return None
        dest = self.music / f"{vid}.m4a"
        os.rename(src, dest)
        self.have[vid] = dest
        return dest


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.cfg = config.Config(
            music_dir=self.tmp / "music", staging_dir=self.tmp / "staging", state_dir=self.tmp / "state",
            playlists=[config.Playlist("Main", "https://x/?list=PL1", "beets")], min_free_gb=0)
        self.cfg.music_dir.mkdir()
        self.store = store.Store(self.cfg.state_dir / "state.db")
        self.addCleanup(self.store.close)
        self.store.put("adopted", True)
        self.yt, self.beets, self.logs = FakeYouTube([A, B]), FakeBeets(self.cfg.music_dir), []

    def sync(self):
        return engine.sync(self.cfg, self.store, self.logs.append, self.yt, self.beets, pause=0)

    def state(self, vid, playlist="Main"):
        return self.store.db.execute("SELECT * FROM tracks WHERE playlist=? AND video_id=?",
                                     (playlist, vid)).fetchone()

    def make_due(self):
        self.store.db.execute("UPDATE tracks SET next_try=0")

    def folder_mode(self):
        self.cfg.playlists = [config.Playlist("Main", "https://x/?list=PL1", "folder", self.cfg.music_dir / "Classical")]
        return self.cfg.music_dir / "Classical"


class SyncTests(Base):
    def test_downloads_each_song_exactly_once(self):
        self.assertTrue(self.sync())
        self.assertTrue(self.sync())
        self.assertEqual(self.yt.downloads, [A, B])
        self.assertEqual(self.state(A)["state"], "done")

    def test_add_and_remove_together_still_finds_the_new_song(self):
        """The old checker compared counts, so removing one and adding one hid the new song."""
        self.sync()
        self.yt.songs = [A, C]
        self.sync()
        self.assertEqual(self.yt.downloads, [A, B, C])
        self.assertTrue((self.cfg.music_dir / f"{B}.m4a").exists(), "leaving a playlist never deletes music")

    def test_new_song_is_found_wherever_it_is_in_the_playlist(self):
        self.sync()
        self.yt.songs = [A, B, C]
        self.sync()
        self.assertEqual(self.yt.downloads[-1], C)

    def test_failed_song_is_retried_until_it_works(self):
        """The old setup counted a failed download as done. This is how five songs were lost."""
        self.yt.errors[A] = YouTubeError("HTTP Error 403: Forbidden")
        self.sync()
        self.assertEqual(self.state(A)["state"], "pending")
        self.assertEqual(self.state(B)["state"], "done", "one bad song must not hold up the rest")
        self.sync()
        self.assertEqual(self.yt.downloads.count(A), 1, "not before its retry time")
        self.make_due()
        del self.yt.errors[A]
        self.sync()
        self.assertEqual(self.state(A)["state"], "done")

    def test_retry_never_gives_up_and_is_reported(self):
        self.yt.errors[A] = YouTubeError("nope")
        for _ in range(12):
            self.sync()
            self.make_due()
        self.assertEqual(self.state(A)["state"], "pending")
        self.assertIn("songs", [h["part"] for h in health.problems(self.store)])

    def test_unavailable_waits_a_week_and_is_not_an_alarm(self):
        self.yt.errors[A] = Unavailable("Video unavailable")
        self.sync()
        self.assertGreater(self.state(A)["next_try"], time.time() + 6 * 86400)
        self.assertEqual(health.problems(self.store), [])

    def test_blocked_stops_the_pass_but_does_not_block_the_queue(self):
        self.yt.errors[A] = Blocked("Sign in to confirm you're not a bot")
        self.assertFalse(self.sync())
        self.assertEqual(self.yt.downloads, [A], "do not hammer YouTube when it refuses")
        self.assertTrue(self.store.get("want_update"))
        self.sync()
        self.assertEqual(self.yt.downloads, [A, B], "the next pass gets on with the other songs")

    def test_unreadable_playlist_changes_nothing(self):
        self.sync()
        self.yt.list_error = YouTubeError("empty")
        self.assertFalse(self.sync())
        self.assertEqual(self.state(A)["state"], "done")

    def test_duplicate_is_settled_and_staging_left_clean(self):
        self.beets.duplicates.add(A)
        self.sync()
        self.assertEqual(self.state(A)["state"], "duplicate")
        self.assertEqual(list(self.cfg.work_dir.iterdir()), [])

    def test_leftovers_never_reach_the_library(self):
        self.yt.errors[A] = YouTubeError("cut off")
        self.sync()
        self.assertEqual(sorted(p.name for p in self.cfg.music_dir.iterdir()), [f"{B}.m4a"])
        self.assertEqual(list(self.cfg.work_dir.iterdir()), [])

    def test_killed_after_beets_import_does_not_download_again(self):
        self.store.add("Main", [(A, "x")])
        self.beets.have[A] = self.cfg.music_dir / "already.m4a"
        self.yt.songs = [A]
        self.sync()
        self.assertEqual(self.yt.downloads, [])
        self.assertEqual(self.state(A)["state"], "done")

    def test_killed_after_folder_move_does_not_make_a_second_copy(self):
        folder = self.folder_mode()
        self.yt.songs = [A]
        with mock.patch.object(self.store, "finish", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.sync()
        self.sync()
        self.assertEqual(self.yt.downloads, [A])
        self.assertEqual(len(list(folder.iterdir())), 1)

    def test_folder_mode_never_overwrites(self):
        folder = self.folder_mode()
        folder.mkdir()
        (folder / f"Song {A}.m4a").write_text("precious")
        self.yt.songs = [A]
        self.sync()
        self.assertEqual((folder / f"Song {A}.m4a").read_text(), "precious")
        self.assertTrue((folder / f"Song {A} [{A}].m4a").exists())

    def test_low_disk_stops_early(self):
        self.cfg.min_free_gb = 10 ** 9
        self.assertFalse(self.sync())
        self.assertEqual(self.yt.downloads, [])

    def test_refuses_to_run_before_adopt(self):
        self.store.put("adopted", False)
        with self.assertRaises(RuntimeError):
            self.sync()

    def test_adopt_fetches_only_missing_songs(self):
        self.store.put("adopted", False)
        self.yt.songs = [A, B, D]
        engine.adopt(self.cfg, self.store, self.yt, {D, "no-longer-l"})
        self.sync()
        self.assertEqual(self.yt.downloads, [D])

    def test_only_one_sync_at_a_time(self):
        with engine.lock(self.cfg, "sync"):
            with self.assertRaises(engine.Busy):
                with engine.lock(self.cfg, "sync"):
                    pass


def album_info(album_id, title, artists, tracks, **more):
    return {"id": album_id, "title": title, "artists": artists, "year": "2013", "type": "Album", "playlist": None,
            "cover": None, "tracks": [{"id": v, "title": t, "artists": artists} for v, t in tracks], **more}


class AlbumTests(Base):
    def setUp(self):
        super().setUp()
        self.cfg.playlists = [config.Playlist("Albums", "https://x/?list=PL2", "albums")]
        self.yt.albums = {
            "RAM": album_info("RAM", "Random Access Memories", ["Daft Punk"],
                              [(A, "Contact"), (B, "Get Lucky (feat. Pharrell)"), (C, "Beyond")]),
            "HITS": album_info("HITS", "Hits 2013", ["Various"], [(D, "Get Lucky")])}
        self.yt.album_of = {A: ("Contact", ["Daft Punk"], "RAM"), B: ("Get Lucky", ["Daft Punk"], "HITS"),
                            C: ("Beyond (Official Audio)", ["Daft Punk"], "RAM")}
        self.folder = self.cfg.music_dir / "Daft Punk" / "Random Access Memories"

    def files(self):
        return sorted(str(p.relative_to(self.cfg.music_dir)) for p in self.cfg.music_dir.rglob("*.*"))

    def test_one_song_brings_the_whole_album_with_proper_tags(self):
        self.yt.songs = [A]
        self.assertTrue(self.sync())
        self.assertEqual([p.name for p in sorted(self.folder.iterdir())],
                         ["Beyond.m4a", "Contact.m4a", "Get Lucky (feat. Pharrell).m4a"])
        self.assertEqual(self.yt.tags[C], {"title": "Beyond", "artist": "Daft Punk", "album_artist": "Daft Punk",
                                           "album": "Random Access Memories", "track": "3/3", "disc": "1/1", "date": "2013"})

    def test_saving_a_whole_album_does_not_pull_in_compilations(self):
        self.yt.songs = [B, A, C]  # B alone would lead to "Hits 2013"
        self.sync()
        self.sync()
        self.assertEqual([a["id"] for a in self.store.albums()], ["RAM"])
        self.assertEqual(sorted(self.yt.downloads), [A, B, C])
        self.assertEqual(self.store.counts("Albums"), {"done": 3})

    def test_songs_already_in_the_album_folder_are_kept(self):
        have = self.cfg.music_dir / "daft punk" / "Random Access Memories"
        have.mkdir(parents=True)
        (have / "02 Get Lucky.m4a").write_text("mine")
        self.yt.songs = [A]
        self.sync()
        self.assertNotIn(B, self.yt.downloads)
        self.assertEqual(len(self.files()), 3)
        self.assertEqual((have / "02 Get Lucky.m4a").read_text(), "mine")

    def test_artist_folder_names_follow_the_config(self):
        self.cfg.artist_folders = {"Daft Punk": "Robots"}
        self.yt.songs = [A]
        self.sync()
        self.assertTrue(all(f.startswith("Robots/Random Access Memories/") for f in self.files()))

    def test_failed_album_song_is_retried(self):
        self.yt.songs = [A]
        self.yt.errors[B] = YouTubeError("HTTP Error 403")
        self.sync()
        self.assertEqual(len(self.files()), 2)
        del self.yt.errors[B]
        self.make_due()
        self.sync()
        self.assertEqual(len(self.files()), 3)
        self.assertEqual(len(self.yt.downloads), 4, "finished songs are not fetched again")

    def test_empty_albums_playlist_is_fine(self):
        self.yt.songs = []
        self.assertTrue(self.sync())

    def test_song_without_an_album_does_not_stop_others(self):
        self.yt.songs = [D, A]
        self.yt.album_of[D] = ("Home recording", ["Someone"], None)
        self.sync()
        self.assertEqual(self.state(D, "Albums")["state"], "unavailable")
        self.assertEqual(len(self.files()), 3)

    def test_dead_album_link_never_brings_another_album(self):
        self.yt.albums["RAM"]["playlist"] = "OLAK5uy_right"
        self.yt.music = lambda command, arg: {"album": "RAM"}
        link = "https://music.youtube.com/playlist?list=OLAK5uy_"
        self.assertEqual(albums.from_link(self.yt, link + "right")["id"], "RAM")
        with self.assertRaisesRegex(YouTubeError, "broken"):
            albums.from_link(self.yt, link + "wrong")

    def test_names_that_must_stay_apart(self):
        self.assertEqual(albums.key("Creepin' (feat. 21 Savage)"), albums.key("Creepin’"))
        for a, b in [("Creepin'", "Creepin' (Instrumental)"), ("After Hours", "After Hours (Deluxe)")]:
            self.assertNotEqual(albums.key(a), albums.key(b))

    def test_old_database_is_upgraded(self):
        p = self.tmp / "old.db"
        db = sqlite3.connect(p)
        db.executescript("""CREATE TABLE tracks (playlist TEXT NOT NULL, video_id TEXT NOT NULL, title TEXT,
            state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0, next_try REAL NOT NULL DEFAULT 0,
            last_error TEXT, path TEXT, added REAL NOT NULL, updated REAL NOT NULL, PRIMARY KEY (playlist, video_id));
            INSERT INTO tracks (playlist, video_id, state, added, updated) VALUES ('Main','x','done',1,1);""")
        db.close()
        for _ in range(2):
            s = store.Store(p)
            self.assertEqual(s.counts("Main"), {"done": 1})
            s.add("album:1", [("y", "t")], extra={"a": 1})
            s.close()


class SeparateDisksTests(Base):
    """The systemd service sees the music and staging folders as different disks."""

    def test_every_move_between_them_works(self):
        import errno
        real_link, real_rename = os.link, os.rename

        def guard(real):
            def move(a, b):
                if (self.cfg.music_dir in Path(a).parents) != (self.cfg.music_dir in Path(b).parents):
                    raise OSError(errno.EXDEV, "Invalid cross-device link")
                return real(a, b)
            return move
        src = self.cfg.work_dir / "new.m4a"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("audio")
        with mock.patch.object(os, "link", guard(real_link)), mock.patch.object(os, "rename", guard(real_rename)):
            song = library.place(src, self.cfg.music_dir / "Classical", "Song", A)
            lyrics._save(song, ".lrc", "[00:01.00] La")
            self.assertFalse(src.exists())
            self.assertEqual({p.name for p in song.parent.iterdir()}, {"Song.m4a", "Song.lrc"})
            singles._set_aside(self.cfg, song)
        self.assertEqual((singles.set_aside_dir(self.cfg) / "Classical/Song.m4a").read_text(), "audio")
        self.assertFalse(song.exists())


class SinglesTests(Base):
    """Real audio and fingerprints, with a small stand-in for Jellyfin's database."""

    def setUp(self):
        super().setUp()
        self.album = self.cfg.music_dir / "Artist" / "Album"
        self.loose = self.cfg.music_dir / "Non-Album" / "Artist"
        self.album.mkdir(parents=True)
        self.loose.mkdir(parents=True)
        self.noise(self.album / "Song.m4a", 1)
        self.single = self.loose / "Song.m4a"
        self.noise(self.single, 1, "64k")  # same recording, different encoding
        self.beets.loose = [("7", self.single, "Song (Official Video)")]
        self.store.add("Main", [(D, "Song")])
        self.store.finish("Main", D, "done", self.single)
        self.store.add("album:X", [(A, "Song")], extra={"artist": "Artist", "album_artist": "Artist"})
        self.store.finish("album:X", A, "done", self.album / "Song.m4a")
        self.store.put_album("X", {"title": "Album", "artist": "Artist", "cover": None, "folder": str(self.album)})
        self.cfg.jellyfin_db = self.tmp / "jf" / "jellyfin.db"
        (self.tmp / "jf" / "playlists" / "Mine").mkdir(parents=True)
        self.jf = sqlite3.connect(self.cfg.jellyfin_db, isolation_level=None)
        self.addCleanup(self.jf.close)
        self.jf.execute("CREATE TABLE BaseItems (Id TEXT, Path TEXT, Name TEXT)")
        self.jf.execute("CREATE TABLE UserData (ItemId TEXT, CustomDataKey TEXT, IsFavorite INT)")
        self.jf.execute("CREATE TABLE LinkedChildren (ParentId TEXT, ChildId TEXT)")
        self.jf.execute("INSERT INTO BaseItems VALUES ('AB-1',?,'Song')", (str(self.single),))

    @staticmethod
    def noise(path, seed, rate="128k", seconds=20):
        """Something with structure: random notes, repeatable by seed."""
        import random
        rnd = random.Random(seed)
        notes = "+".join(f"sin({rnd.randint(200, 2000)}*2*PI*t)*between(t,{i},{i + 1})" for i in range(seconds))
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"aevalsrc='{notes}':d={seconds}",
                        "-c:a", "aac", "-b:a", rate, str(path)], check=True)

    def replace(self):
        singles.replace_singles(self.cfg, self.store, self.beets, self.logs.append)

    def test_album_copy_replaces_the_single_which_is_kept_aside(self):
        self.replace()
        self.assertFalse(self.single.exists())
        self.assertTrue((singles.set_aside_dir(self.cfg) / "Non-Album/Artist/Song.m4a").is_file())
        self.assertEqual(self.beets.loose, [])
        self.assertEqual(self.state(D)["path"], str(self.album / "Song.m4a"))
        self.assertEqual(self.state(D)["state"], "done", "so it is not downloaded again")

    def test_favourites_and_playlists_are_respected(self):
        self.jf.execute("INSERT INTO UserData VALUES ('AB-1', 'k', 1)")
        self.replace()
        self.assertTrue(self.single.exists())
        self.jf.execute("DELETE FROM UserData")
        self.jf.execute("INSERT INTO UserData VALUES (?, 'ab-1', 1)", (jellyfin.PARKED,))
        self.assertIn("favourite", singles._wanted_in_jellyfin(self.cfg, self.single), "lost by the upgrade")
        self.jf.execute("DELETE FROM UserData")
        self.jf.execute("INSERT INTO LinkedChildren VALUES ('list', 'AB-1')")
        self.assertIn("playlist", singles._wanted_in_jellyfin(self.cfg, self.single))
        self.jf.execute("DELETE FROM LinkedChildren")
        self.replace()
        self.assertTrue(self.single.exists(), "looked at again only the next day")
        with mock.patch.object(singles.time, "strftime", return_value="2099-01-01"):
            self.replace()
        self.assertFalse(self.single.exists())
        (self.tmp / "jf/playlists/Mine/playlist.xml").write_text(f"<Path>{self.single}</Path>")
        self.assertIn("playlist", singles._wanted_in_jellyfin(self.cfg, self.single))

    def test_playlists_that_fill_themselves_do_not_count(self):
        xml = self.tmp / "jf/playlists/Mine/playlist.xml"
        text = "<Item><LocalTitle>{}</LocalTitle><Path>" + str(self.single) + "</Path></Item>"
        self.jf.execute("INSERT INTO BaseItems VALUES ('smart', NULL, 'Most Played [Smart]'), ('own', NULL, 'Smart Songs')")
        self.jf.execute("INSERT INTO LinkedChildren VALUES ('smart', 'AB-1')")
        xml.write_text(text.format("Most Played [Smart]"))
        self.assertIsNone(singles._wanted_in_jellyfin(self.cfg, self.single))
        xml.write_text(text.format("Smart Songs"))
        self.assertIn("playlist", singles._wanted_in_jellyfin(self.cfg, self.single), "own playlist, in its file")
        xml.write_text(text.format("Most Played [Smart]"))
        self.jf.execute("INSERT INTO LinkedChildren VALUES ('own', 'AB-1')")
        self.assertIn("playlist", singles._wanted_in_jellyfin(self.cfg, self.single), "own playlist as well as a smart one")
        self.jf.execute("DELETE FROM LinkedChildren WHERE ParentId='own'")
        self.jf.execute("INSERT INTO UserData VALUES ('AB-1', 'k', 1)")
        self.assertIn("favourite", singles._wanted_in_jellyfin(self.cfg, self.single))
        self.jf.execute("DELETE FROM UserData")
        self.replace()
        self.assertFalse(self.single.exists())
        self.assertTrue((singles.set_aside_dir(self.cfg) / "Non-Album/Artist/Song.m4a").is_file())

    def test_any_doubt_keeps_the_single(self):
        self.cfg.jellyfin_db = self.tmp / "nope.db"
        self.replace()
        self.assertTrue(self.single.exists())
        self.cfg.jellyfin_db = None
        self.assertTrue(singles._wanted_in_jellyfin(self.cfg, self.single))

    def test_same_title_but_other_recording_or_version_stays(self):
        self.single.unlink()
        self.noise(self.single, 2)
        self.replace()
        self.assertTrue(self.single.exists())
        self.assertNotEqual(singles.title_key("Song (Live)"), singles.title_key("Song"))
        self.assertEqual(singles.title_key("Song (feat. X) [Remastered 2009]"), singles.title_key("Song"))

    def test_new_single_is_skipped_if_an_album_has_it(self):
        self.assertEqual(singles.album_copy(self.cfg, self.single, "Song"), self.album / "Song.m4a")
        self.assertIsNone(singles.album_copy(self.cfg, self.single, "Another"))


class LyricsTests(Base):
    SYNCED = "[00:01.00] La la"

    def setUp(self):
        super().setUp()
        self.cfg.jellyfin_db = self.tmp / "jellyfin.db"
        self.cfg.artist_folders = {"Kanye West": "Kanye"}
        self.jf = sqlite3.connect(self.cfg.jellyfin_db, isolation_level=None)
        self.addCleanup(self.jf.close)
        self.jf.execute("CREATE TABLE BaseItems (Id TEXT, Type TEXT, Path TEXT, Name TEXT, Artists TEXT, RunTimeTicks INT)")
        self.jf.execute("CREATE TABLE MediaStreamInfos (ItemId TEXT, StreamType INT)")
        self.asked = []

    def song(self, path, name="", artists=None, seconds=200):
        p = self.cfg.music_dir / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
        self.jf.execute("INSERT INTO BaseItems VALUES (?,?,?,?,?,?)",
                        (path, jellyfin.AUDIO, str(p), name, artists, seconds * 10 ** 7))
        return p

    def result(self, artist, title, duration=200, synced=SYNCED, plain="La la"):
        return {"artistName": artist, "trackName": title, "duration": duration, "syncedLyrics": synced, "plainLyrics": plain}

    def fetch(self, *results):
        def search(q):
            self.asked.append(q)
            return list(results)
        return lyrics.fetch_missing(self.cfg, self.store, self.logs.append, search, pause=0)

    def test_featured_artists_and_accents_do_not_matter(self):
        p = self.song("The Weeknd/Features/Curve.m4a", "Curve", "Gucci Mane feat. The Weeknd")
        q = self.song("X/Y/Blue Christmas.m4a", "Blue Christmas", "Céline Dion")
        self.assertEqual(self.fetch(self.result("Gucci Mane", "Curve (feat. The Weeknd)"),
                                    self.result("Celine Dion", "Blue Christmas")), 2)
        self.assertEqual(p.with_suffix(".lrc").read_text(), self.SYNCED + "\n")
        self.assertTrue(q.with_suffix(".lrc").exists())

    def test_untagged_songs_use_the_file_and_folder_name(self):
        a = self.song("Kanye/Graduation/03 Stronger.m4a", "03 Stronger")
        b = self.song("Christmas/Wham! - Last Christmas (Official Video).m4a", "Wham! - Last Christmas")
        self.assertEqual(self.fetch(self.result("Kanye West", "Stronger"), self.result("Wham!", "Last Christmas")), 2)
        self.assertTrue(a.with_suffix(".lrc").exists() and b.with_suffix(".lrc").exists())

    def test_wrong_lyrics_are_never_taken(self):
        p = self.song("A/B/Song.m4a", "Song", "Artist")
        self.assertEqual(self.fetch(self.result("Artist", "Song", 300), self.result("Someone Else", "Song"),
                                    self.result("Artist", "Song (Live)"), self.result("Artist", "Other")), 0)
        self.assertFalse(lyrics._sidecar(p))

    def test_unsynced_lyrics_are_a_fallback(self):
        p = self.song("A/B/Song.m4a", "Song", "Artist")
        self.fetch(self.result("Artist", "Song", 206), self.result("Artist", "Song", synced=None, plain="Words"))
        self.assertEqual(p.with_suffix(".txt").read_text(), "Words\n")

    def test_tags_of_another_song_are_not_trusted(self):
        self.song("Akon/Hits/Akon - Smack That (Official Video).m4a", "Smack Dab in the Middle", "Janice McClain")
        self.assertEqual(self.fetch(self.result("Janice McClain", "Smack Dab in the Middle")), 0)
        fits = lambda name, title: lyrics.tag_fits_file(self.cfg, self.cfg.music_dir / name, title)
        self.assertTrue(fits("M/A/10AMSave The World.m4a", "10AM / Save the World"))
        self.assertTrue(fits("Non-Album/My Love to Keep Me Warm [Mv/06mE].m4a", "My Love to Keep Me Warm"))

    def test_misses_wait_and_existing_lyrics_are_kept(self):
        self.song("A/B/Song.m4a", "Song", "Artist")
        mine = self.song("A/B/Mine.m4a", "Mine", "Artist").with_suffix(".lrc")
        mine.write_text("my own")
        self.fetch()
        n = len(self.asked)
        self.fetch(self.result("Artist", "Mine"))
        self.assertEqual(len(self.asked), n, "not asked again the same day")
        self.assertEqual(mine.read_text(), "my own")

    def test_unreachable_service_blames_no_song(self):
        p = self.song("A/B/Song.m4a", "Song", "Artist")
        with mock.patch.object(lyrics, "_search", side_effect=lyrics.Unreachable("HTTP 500")):
            lyrics.fetch_missing(self.cfg, self.store, self.logs.append)
        with mock.patch.object(lyrics, "_search", side_effect=lyrics.Busy()):
            lyrics.fetch_missing(self.cfg, self.store, self.logs.append)
        self.assertTrue(self.store.lyrics_due(p))

    def test_songs_with_lyrics_in_jellyfin_are_left_alone(self):
        self.song("A/B/Song.m4a", "Song", "Artist")
        self.jf.execute("INSERT INTO MediaStreamInfos VALUES ('A/B/Song.m4a', 0), ('A/B/Song.m4a', 5)")
        self.fetch(self.result("Artist", "Song"))
        self.assertEqual(self.asked, [])

    def test_small_batches(self):
        for i in range(5):
            self.song(f"A/B/Song{i}.m4a", f"Song{i}", "Artist")
        search = lambda q: []
        lyrics.fetch_missing(self.cfg, self.store, self.logs.append, search, songs=2, pause=0)
        self.assertEqual(self.store.lyrics_counts()[1], 2)
        lyrics.fetch_missing(self.cfg, self.store, self.logs.append, search, songs=9, pause=0)
        self.assertEqual(self.store.lyrics_counts()[1], 5)


class JellyfinDatabaseTests(Base):
    """Jellyfin's folder is not ours to write in, which matters when the database is idle."""

    def setUp(self):
        super().setUp()
        self.folder = self.tmp / "data"
        self.folder.mkdir()
        self.file = self.folder / "jellyfin.db"
        self.server = sqlite3.connect(self.file, isolation_level=None)
        self.server.execute("PRAGMA journal_mode=WAL")
        self.server.execute("CREATE TABLE BaseItems (Path TEXT, Type TEXT)")
        self.add("a")
        self.addCleanup(self.folder.chmod, 0o755)

    def add(self, name):
        self.server.execute("INSERT INTO BaseItems VALUES (?,?)", (name, jellyfin.AUDIO))

    def close(self):
        self.server.close()
        os.utime(self.file, (1e9, 1e9))
        self.file.chmod(0o444)
        self.folder.chmod(0o555)

    def test_idle_database_is_read_without_touching_the_folder(self):
        self.close()
        before = self.file.read_bytes()
        with self.assertRaises(sqlite3.OperationalError):  # why the copy is needed at all
            sqlite3.connect(f"file:{self.file}?mode=ro", uri=True).execute("SELECT * FROM BaseItems")
        self.assertEqual(jellyfin.unknown(self.file, ["a", "b"]), ["b"])
        self.assertEqual(os.listdir(self.folder), ["jellyfin.db"])
        self.assertEqual(self.file.read_bytes(), before)

    def test_busy_database_is_read_including_its_latest_changes(self):
        self.folder.chmod(0o555)
        with jellyfin.reading(self.file) as db:
            count = lambda: db.execute("SELECT count(*) FROM BaseItems").fetchone()[0]
            self.assertEqual(count(), 1)
            self.add("b")
            self.assertEqual(count(), 1, "one unchanging view")
        self.assertEqual(jellyfin.unknown(self.file, ["a", "b"]), [])

    def test_a_copy_taken_during_a_write_is_thrown_away(self):
        self.close()
        real = Path.read_bytes

        def meanwhile(path):
            data = real(path)
            os.utime(path, (1.1e9, 1.1e9))
            return data
        with mock.patch.object(Path, "read_bytes", meanwhile):
            self.assertIsNone(jellyfin._idle_copy(self.file))
        self.assertIsNotNone(jellyfin._idle_copy(self.file))

    def test_unreadable_database_is_an_error_not_an_empty_library(self):
        self.close()
        with mock.patch.object(jellyfin, "_idle_copy", return_value=None), mock.patch.object(jellyfin.time, "sleep"), \
                self.assertRaises(sqlite3.Error):
            jellyfin.unknown(self.file, ["a"])
        with self.assertRaises(sqlite3.Error):
            jellyfin.unknown(self.tmp / "missing.db", ["a"])


class HistoryTests(Base):
    def collect(self, script):
        fake = self.tmp / "run.sh"
        fake.write_text("#!/bin/sh\n" + script)
        fake.chmod(0o755)
        self.cfg.jellyfin_db = self.tmp / "jellyfin.db"
        with mock.patch.object(cli, "WRAPPED", fake), mock.patch.object(cli, "log", self.logs.append):
            cli._history(self.cfg, self.store)
        return {h["part"]: h for h in self.store.health()}

    def test_collects_then_builds(self):
        h = self.collect(f'echo "$1" >> {self.tmp}/calls')
        self.assertEqual((self.tmp / "calls").read_text().split(), ["collect", "auto"])
        self.assertFalse(h["history"]["failing_since"] or h["recap"]["failing_since"])

    def test_failure_is_recorded_not_raised(self):
        h = self.collect("echo 'wrapped collect: no database' >&2; exit 1")
        self.assertIn("no database", h["history"]["last_error"])


class HealthTests(Base):
    def test_one_notice_then_quiet_then_recovery(self):
        self.cfg.notify_command = ["sh", "-c", f'echo "$0" >> {self.tmp}/notices']
        self.store.bad("mirror", "timed out")
        health.report(self.cfg, self.store, self.logs.append)
        self.assertFalse((self.tmp / "notices").exists(), "short outages are nobody's business")
        self.store.db.execute("UPDATE health SET failing_since=failing_since-90000")
        for _ in range(3):
            health.report(self.cfg, self.store, self.logs.append)
        self.store.ok("mirror")
        for _ in range(3):
            health.report(self.cfg, self.store, self.logs.append)
        lines = (self.tmp / "notices").read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("working again", lines[1])

    def report(self, answers):
        """Run report() once per answer of a make-believe Discord; returns the messages it accepted."""
        self.cfg.discord_webhook = "https://discord.com/api/webhooks/1/SECRET"
        got = []
        for answer in answers:
            def urlopen(request, timeout):
                if answer:
                    raise answer
                got.append(json.loads(request.data)["content"])
                return mock.MagicMock()
            with mock.patch.object(health.urllib.request, "urlopen", urlopen):
                health.report(self.cfg, self.store, self.logs.append)
        self.assertNotIn("SECRET", "".join(self.logs))
        return got

    def test_discord_gets_the_error_once_and_the_recovery(self):
        self.store.bad("songs", "disk on fire")
        got = self.report([None, None, None])
        self.assertEqual(len(got), 1)
        self.assertIn("disk on fire", got[0])
        self.store.ok("songs")
        got = self.report([None, None])
        self.assertEqual(len(got), 1)
        self.assertIn("working again", got[0])

    def test_a_failing_channel_does_not_repeat_the_other(self):
        self.cfg.notify_command = ["sh", "-c", f'echo "$0" >> {self.tmp}/notices']
        self.store.bad("songs", "disk on fire")
        down = health.urllib.error.URLError("no route")
        gone = health.urllib.error.HTTPError("https://discord.com/api/webhooks/1/SECRET", 404, "x", {}, None)
        self.assertEqual(len(self.report([down, gone, TimeoutError("slow"), None, None])), 1, "arrives once it can")
        self.assertEqual(len((self.tmp / "notices").read_text().splitlines()), 1)
        self.cfg.notify_command = ["false"]  # nobody is logged in
        self.store.ok("songs")
        self.assertEqual(len(self.report([None, None, None])), 1)

    def test_long_errors_fit_and_cannot_break_out(self):
        self.store.bad("songs", "```@everyone " + "x" * 5000)
        got = self.report([None])[0]
        self.assertLess(len(got), 2000)
        self.assertEqual(got.count("```"), 2)

    def test_webhook_must_be_discords_and_is_never_shown(self):
        good = "https://discordapp.com/api/webhooks/123/ab_C-d"
        p = self.tmp / "c.toml"
        for url in (good, "https://example.com/api/webhooks/123/SECRET", "SECRET"):
            p.write_text(f'[paths]\nmusic="/m"\nstaging="/s"\nstate="/t"\n[options]\ndiscord_webhook="{url}"\n'
                         '[[playlist]]\nname="A"\nurl="https://x/?list=PL1"\nmode="beets"\n')
            if url == good:
                cfg = config.load(p)
                self.assertEqual(cfg.discord_webhook, url)
                self.assertNotIn("ab_C-d", repr(cfg))
            else:
                with self.assertRaises(config.ConfigError) as e:
                    config.load(p)
                self.assertNotIn("SECRET", str(e.exception))


    def test_removed_parts_cannot_raise_alarms(self):
        self.store.bad("mirror", "timed out")
        self.store.ok("disk")
        self.store.keep_only({"disk"})
        self.assertEqual([h["part"] for h in self.store.health()], ["disk"])


class YouTubeTests(Base):
    def fake_tool(self, script):
        d = self.tmp / "bin"
        d.mkdir(exist_ok=True)
        (d / "yt-dlp").write_text("#!/bin/sh\n" + script)
        (d / "yt-dlp").chmod(0o755)
        return youtube.YouTube(d)

    def test_error_kinds(self):
        for text, kind in {
            "ERROR: [youtube] x: This video is not available": Unavailable,
            "ERROR: [youtube] x: Private video. Sign in if you've been granted access": Unavailable,
            "ERROR: unable to download video data: HTTP Error 403: Forbidden": YouTubeError,
            "ERROR: [youtube] x: Sign in to confirm you’re not a bot": Blocked,
            "ERROR: Unable to download webpage: [Errno -3] Temporary failure in name resolution": Blocked,
            "timed out": YouTubeError,
        }.items():
            self.assertIs(type(youtube.classify(text)), kind, text)

    def test_playlist_problems_are_errors_not_empty_lists(self):
        for script in ("echo '{\"entries\": []}'", "echo garbage", "echo 'ERROR: boom' >&2; exit 1", "echo null"):
            with self.assertRaises(YouTubeError, msg=script):
                self.fake_tool(script).playlist("https://x/?list=1")
        entries = json.dumps({"entries": [{"id": A, "title": "T"}, None, {"id": "bad"}]})
        self.assertEqual(self.fake_tool(f"echo '{entries}'").playlist("u"), [(A, "T")])

    def test_verify_accepts_good_and_rejects_bad_audio(self):
        good = self.tmp / "good.m4a"
        tone(good)
        youtube.verify(good, 3)
        with self.assertRaisesRegex(YouTubeError, "cut short"):
            youtube.verify(good, 60)
        cut = self.tmp / "cut.m4a"
        cut.write_bytes(good.read_bytes()[: good.stat().st_size // 2])
        empty = self.tmp / "empty.m4a"
        empty.touch()
        for bad in (cut, empty):
            with self.assertRaises(YouTubeError):
                youtube.verify(bad, 3)

    def test_download_checks_and_tags_the_file(self):
        tone(self.tmp / "src.m4a")
        info = json.dumps({"id": D, "title": "Ella Fitzgerald - Sleigh Ride (Official Video)", "duration": 3})
        yt = self.fake_tool(f"""while [ "$1" != -o ]; do shift; done
d=$(dirname "$2"); cp {self.tmp}/src.m4a "$d/{D}.m4a"; echo '{info}' > "$d/{D}.info.json" """)
        work = self.tmp / "work"
        work.mkdir()
        song = yt.download(D, work)
        self.assertEqual((song.artist, song.title), ("Ella Fitzgerald", "Sleigh Ride"))
        tags = proc.run(["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json", song.file], 30).out
        self.assertEqual(json.loads(tags)["format"]["tags"]["artist"], "Ella Fitzgerald")

    def test_clean_tags(self):
        for info, want in [
            ({"title": "Baby, It's Cold Outside", "channel": "Dean Martin"}, ("Baby, It's Cold Outside", "Dean Martin")),
            ({"title": "Somewhere I Belong (Official Music Video) [4K UPGRADE] – Linkin Park", "channel": "Linkin Park"},
             ("Somewhere I Belong", "Linkin Park")),
            ({"title": "x", "track": "In the End", "artists": ["Linkin Park"]}, ("In the End", "Linkin Park")),
            ({"title": "We Wish You The Merriest", "channel": "Frank Sinatra - Topic"},
             ("We Wish You The Merriest", "Frank Sinatra")),
            ({"title": "(Official Audio)", "channel": "Z"}, ("(Official Audio)", "Z")),
        ]:
            self.assertEqual(youtube.clean_tags({"id": A, **info}), want)


class ProcTests(unittest.TestCase):
    def test_timeout_kills_children_too(self):
        start = time.time()
        r = proc.run(["sh", "-c", "sleep 60 & sleep 60"], timeout=0.5)
        self.assertTrue(r.timed_out and not r.ok)
        self.assertLess(time.time() - start, 5)

    def test_missing_program_is_a_result_not_a_crash(self):
        self.assertFalse(proc.run(["/no/such/program"], 5).ok)

    def test_safe_name(self):
        self.assertEqual(library.safe_name("AC/DC"), "AC_DC")
        self.assertEqual(library.safe_name("../../etc"), "_.._etc")
        self.assertLessEqual(len(library.safe_name("é" * 500).encode()), 180)


class BeetsTests(Base):
    """A stand-in `beet` that reports a duplicate until its stale entry is removed."""

    def make_beets(self, stale_path, title="Sleigh Ride (remastered)"):
        d = self.tmp
        (d / "db").write_text(f"7\t{stale_path}\t{title}\t$ytid\n")
        (d / "beet").write_text(f"""#!/bin/sh
case "$*" in
  *import*) if [ -s {d}/db ]; then echo "This item is already in the library!"
            else for f; do :; done; mv "$f" {d}/music/new.m4a; echo {d}/music/new.m4a > {d}/found; fi ;;
  *ytid::*) cat {d}/found 2>/dev/null; true ;;
  ls*) cat {d}/db ;;
  remove*) : > {d}/db ;;
esac
""")
        (d / "beet").chmod(0o755)
        self.cfg.beet = str(d / "beet")
        (d / "song.m4a").write_text("x")
        return library.Beets(self.cfg)

    def test_real_duplicate_is_left_alone(self):
        (self.tmp / "have.m4a").write_text("x")
        b = self.make_beets(self.tmp / "have.m4a")
        self.assertIsNone(b.add(self.tmp / "song.m4a", A, "Sleigh Ride"))

    def test_entry_without_a_file_does_not_block_the_song(self):
        b = self.make_beets("/gone.m4a")
        self.assertEqual(b.add(self.tmp / "song.m4a", A, "Sleigh Ride"), self.cfg.music_dir / "new.m4a")

    def test_other_songs_missing_files_are_not_touched(self):
        b = self.make_beets("/gone.m4a", title="White Christmas")
        self.assertIsNone(b.add(self.tmp / "song.m4a", A, "Sleigh Ride"))
        self.assertIn("White Christmas", (self.tmp / "db").read_text())


class MirrorTests(Base):
    """Real rsync, with a stand-in `ssh` that runs the remote side on this machine."""

    def setUp(self):
        super().setUp()
        self.remote = self.tmp / "remote"
        self.remote.mkdir()
        self.cfg.mirror = config.Mirror("h", "u", Path("/k"), f"{self.remote}/", min_files=3, max_delete=2)
        for i in range(5):
            (self.cfg.music_dir / f"{i}.m4a").write_text(str(i))
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "ssh").write_text('#!/bin/sh\nwhile [ "$1" != rsync ]; do shift; done\nexec "$@"\n')
        (bin_dir / "ssh").chmod(0o755)
        p = mock.patch.dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}")
        p.start()
        self.addCleanup(p.stop)

    def names(self):
        return sorted(p.name for p in self.remote.iterdir())

    def test_copies_and_deletes_a_few(self):
        (self.remote / "old.m4a").write_text("x")
        mirror.mirror(self.cfg, self.logs.append)
        self.assertEqual(self.names(), [f"{i}.m4a" for i in range(5)])

    def test_refuses_mass_deletion(self):
        for i in range(3):
            (self.remote / f"keep{i}").write_text("x")
        with self.assertRaisesRegex(mirror.MirrorError, "would delete 3"):
            mirror.mirror(self.cfg, self.logs.append)
        self.assertEqual(self.names(), ["keep0", "keep1", "keep2"])

    def test_refuses_when_local_library_is_emptied(self):
        (self.remote / "keep").write_text("x")
        for f in self.cfg.music_dir.iterdir():
            f.unlink()
        with self.assertRaisesRegex(mirror.MirrorError, "refusing"):
            mirror.mirror(self.cfg, self.logs.append)
        self.assertEqual(self.names(), ["keep"])

    def test_unreachable_server_is_an_error(self):
        (self.tmp / "bin" / "ssh").write_text("#!/bin/sh\necho 'connect: Connection timed out' >&2\nexit 255\n")
        with self.assertRaises(mirror.MirrorError):
            mirror.mirror(self.cfg, self.logs.append)


class UpdateTests(Base):
    def setUp(self):
        super().setUp()
        base = self.cfg.state_dir / "runtime"
        (base / "venv-1" / "bin").mkdir(parents=True)
        (base / "current").symlink_to("venv-1")
        self.base = base
        p = mock.patch.object(runtime, "run", return_value=proc.Result(0, "2099.1.1", ""))
        self.run = p.start()
        self.addCleanup(p.stop)
        self.run.side_effect = lambda cmd, **k: (
            (Path(cmd[-1]) / "bin").mkdir(parents=True) if "venv" in map(str, cmd) else None,
            proc.Result(0, "2099.1.1", ""))[1]

    def test_bad_update_keeps_the_working_version(self):
        with mock.patch.object(runtime, "_prove", side_effect=YouTubeError("broken release")):
            with self.assertRaises(YouTubeError):
                runtime.update(self.cfg, self.store, self.logs.append)
        self.assertEqual(os.readlink(self.base / "current"), "venv-1")
        self.assertEqual([d.name for d in self.base.glob("venv-*")], ["venv-1"])

    def test_good_update_switches_and_can_roll_back(self):
        with mock.patch.object(runtime, "_prove"):
            runtime.update(self.cfg, self.store, self.logs.append)
        self.assertNotEqual(os.readlink(self.base / "current"), "venv-1")
        self.assertFalse(runtime.due(self.store))
        runtime.rollback(self.cfg, self.logs.append)
        self.assertEqual(os.readlink(self.base / "current"), "venv-1")


class ConfigTests(Base):
    def test_example_is_valid_and_mistakes_are_named(self):
        text = (config.ROOT / "config.example.toml").read_text()
        f = self.tmp / "c.toml"
        f.write_text(text)
        self.assertEqual(len(config.load(f).playlists), 3)
        for old, new, message in [
            ('mode = "beets"', 'mode = "beet"', "mode must be"),
            ("max_delete", "max_deletes", "unknown setting"),
            ('folder = "/mnt/jellyfin/music/Classical"', 'folder = "/tmp/x"', "must be inside"),
            ('remote_dir = "/mnt/jellyfin/music/"', 'remote_dir = "/"', "remote_dir"),
            ('name = "Main"', 'name = "Main', "c.toml"),
        ]:
            f.write_text(text.replace(old, new, 1))
            with self.assertRaisesRegex(config.ConfigError, message):
                config.load(f)


if __name__ == "__main__":
    unittest.main()
