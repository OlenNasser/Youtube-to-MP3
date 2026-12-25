"""Put finished songs where Jellyfin already looks, using the existing layout.

beets mode:   beets tags the song and files it as Non-Album/Artist/Title, in the same
              beets library as before.
folder mode:  the song goes straight into one folder (Classical).

Both end in a rename on one filesystem, so Jellyfin sees a whole song or nothing.
"""

import errno
import os
import shutil
import re
import unicodedata
from pathlib import Path

from .proc import run


class LibraryError(Exception):
    pass


def safe_name(text, limit=180):
    name = re.sub(r"[/\x00-\x1f]", "_", text).strip().lstrip(".") or "untitled"
    while len(name.encode()) > limit:
        name = name[:-1]
    return name.strip()


def _link(src, dest):
    try:
        os.link(src, dest)
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        # The service sees staging and music as different disks: copy next to dest first.
        part = dest.with_name(f".{os.getpid()}.part")
        try:
            shutil.copyfile(src, part)
            with open(part, "rb") as f:
                os.fsync(f.fileno())
            os.link(part, dest)
        finally:
            part.unlink(missing_ok=True)


def place(src, folder, title, vid, before=lambda dest: None):
    """Move src into folder without ever replacing an existing file. Returns the new path.

    before(dest) is called just ahead of the move, so a crash right after it can be recognised.
    """
    folder.mkdir(parents=True, exist_ok=True)
    base = safe_name(title)
    for name in (f"{base}{src.suffix}", f"{base} [{vid}]{src.suffix}"):
        dest = folder / name
        if dest.exists():
            continue
        before(dest)
        try:
            _link(src, dest)  # atomic, and fails if dest exists
        except FileExistsError:
            continue
        break
    else:
        raise LibraryError(f"{dest} already exists")
    src.unlink()
    return dest


class Beets:
    def __init__(self, cfg):
        self.beet, self.music = cfg.beet, cfg.music_dir
        self.overlay = cfg.state_dir / "beets-overlay.yaml"
        self.overlay.parent.mkdir(parents=True, exist_ok=True)
        # Layered over the user's own beets config, which is left alone. With "ask", a quiet
        # import still skips duplicates, but says so; "skip" would do it without a word.
        self.overlay.write_text(
            "import:\n  move: yes\n  copy: no\n  resume: no\n  incremental: no\n"
            "  quiet_fallback: asis\n  duplicate_action: ask\n"
            f"match:\n  strong_rec_thresh: {float(cfg.beets_match_threshold)}\n", "utf-8")

    def find(self, vid):
        """Path of the song in the beets library, or None."""
        r = run([self.beet, "ls", "-f", "$path", f"ytid::^{vid}$"], timeout=60)
        if not r.ok:
            raise LibraryError(f"beets lookup failed: {r.last_error()}")
        for line in r.out.splitlines():
            if line and Path(line).is_file():
                return Path(line)
        return None

    def add(self, src, vid, title):
        """Import one file. Returns its library path, or None if beets already had the song."""
        for attempt in (1, 2):
            r = run([self.beet, "-c", self.overlay, "import", "-q", "-s", f"--set=ytid={vid}", src], timeout=600)
            found = self.find(vid)
            if found:
                if self.music not in found.parents:
                    raise LibraryError(f"beets filed the song outside {self.music}: {found}")
                return found
            if not (r.ok and src.exists() and "already in the library" in r.out + r.err):
                raise LibraryError(f"beets did not import the song: {r.last_error()}")
            # beets also says "already in the library" for songs whose file is long gone.
            # Forget such an entry and import again, or the song would be lost for good.
            if attempt == 2 or not self._forget_missing(vid, title):
                return None

    def singles(self, folder):
        """[(beets id, path, title)] of the loose songs in folder."""
        r = run([self.beet, "ls", "-f", "$id\t$path\t$title", "singleton:true"], timeout=60)
        if not r.ok:
            raise LibraryError(f"beets lookup failed: {r.last_error()}")
        rows = [line.split("\t") for line in r.out.splitlines()]
        return [(x[0], Path(x[1]), x[2]) for x in rows if len(x) == 3 and folder in Path(x[1]).parents]

    def forget(self, item):
        """Drop one entry from the beets database. Without -d this deletes no files."""
        r = run([self.beet, "remove", "-f", f"id:{item}"], timeout=60)
        if not r.ok:
            raise LibraryError(f"beets could not forget item {item}: {r.last_error()}")

    def _forget_missing(self, vid, title):
        r = run([self.beet, "ls", "-f", "$id\t$path\t$title\t$ytid", "singleton:true"], timeout=60)
        if not r.ok:
            raise LibraryError(f"beets lookup failed: {r.last_error()}")
        dropped, wanted = 0, _words(title)
        for line in r.out.splitlines():
            parts = line.split("\t")
            if len(parts) != 4 or Path(parts[1]).exists() or not _words(parts[2]):
                continue
            if parts[3] == vid or f" {_words(parts[2])} " in f" {wanted} ":
                # Without -d this only edits the beets database; it deletes no files.
                dropped += run([self.beet, "remove", "-f", f"id:{parts[0]}"], timeout=60).ok
        return dropped


def _words(text):
    """Title as plain words: no accents, no "(remastered)" and the like."""
    text = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    short = re.sub(r"[(\[].*?[)\]]", " ", text)
    return " ".join(re.findall(r"\w+", short) or re.findall(r"\w+", text))
