"""Run with:  python3 -m unittest discover tests

Uses temporary folders only: never the real library, beets database, or network.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from jellysync import albums, config, engine, health, library, mirror, proc, runtime, store, youtube  # noqa: E402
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
        self.music, self.have, self.duplicates = music, {}, set()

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
        import sqlite3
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
