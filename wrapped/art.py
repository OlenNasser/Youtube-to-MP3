"""Cover art as small embedded JPEGs."""
import base64
import subprocess
from pathlib import Path

from . import names

FFMPEG = "/usr/bin/ffmpeg"


def _jpeg(path, size):
    scale = f"scale={size}:{size}:force_original_aspect_ratio=increase,crop={size}:{size}"
    command = [FFMPEG, "-v", "error", "-nostdin", "-i", f"file:{path}", "-map", "0:v:0",
               "-frames:v", "1", "-vf", scale, "-q:v", "5", "-f", "image2pipe", "-c:v", "mjpeg", "-"]
    try:
        done = subprocess.run(command, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode or not done.stdout:
        return None
    return "data:image/jpeg;base64," + base64.b64encode(done.stdout).decode()


class Covers:
    def __init__(self, library=None, metadata=None):
        self.metadata = metadata
        self.songs, self.albums, self.artists, self.cache = {}, {}, {}, {}
        if not library:
            return
        for item in library.items.values():
            artist, title = names.resolve(item["Artists"], item["AlbumArtists"], item["Name"],
                                          item["Path"])
            self.songs.setdefault(names.song_key(artist, title), []).append(item)
        for item in library.albums:
            self.albums.setdefault(names.fold(item["Name"]), item)
        for item in library.artists:
            name = names.primary_artist(item["Name"])
            if item["Images"] and (names.fold(name) not in self.artists or name == item["Name"]):
                self.artists[names.fold(name)] = item

    def _cached_image(self, item):
        """The Primary image Jellyfin lists for an item."""
        for entry in ((item or {}).get("Images") or "").split("|"):
            fields = entry.split("*")
            if len(fields) > 2 and fields[2] == "Primary":
                path = fields[0]
                if self.metadata:
                    path = path.replace("%MetadataPath%", str(self.metadata))
                return path
        return None

    def _first(self, candidates, size):
        for path in candidates:
            if not path or not Path(path).is_file():
                continue
            if (path, size) not in self.cache:
                self.cache[path, size] = _jpeg(path, size)
            if self.cache[path, size]:
                return self.cache[path, size]
        return None

    def song(self, key, paths, size=360):
        items = self.songs.get(key, [])
        files = list(paths) + [i["Path"] for i in items]
        candidates = []
        for file in filter(None, files):
            folder = Path(file).parent
            if folder.name.casefold() not in names.GENERIC_FOLDERS:
                candidates.append(str(folder / "cover.jpg"))
            candidates.append(file)
        candidates += [self._cached_image(i) for i in items]
        return self._first(candidates, size)

    def album(self, title, paths, size=360):
        candidates = [str(Path(p).parent / "cover.jpg") for p in paths] + list(paths)
        candidates.append(self._cached_image(self.albums.get(names.fold(title))))
        return self._first(candidates, size)

    def artist(self, name, size=480):
        return self._first([self._cached_image(self.artists.get(names.fold(name)))], size)
