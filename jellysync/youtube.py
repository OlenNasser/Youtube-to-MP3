"""Everything that talks to YouTube, through yt-dlp."""

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .proc import run

VIDEO_ID = re.compile(r"[\w-]{11}")


class YouTubeError(Exception):
    """Something went wrong with one song. Try it again later."""


class Unavailable(YouTubeError):
    """The song is gone, private or blocked. Retrying soon is pointless."""


class Blocked(YouTubeError):
    """The network is down or YouTube is refusing us. Stop this pass."""


_BLOCKED = re.compile(
    r"not a bot|HTTP Error 429|Too Many Requests|rate.?limited|Unable to download (webpage|API page)"
    r"|Network is unreachable|name resolution|Name or service not known|getaddrinfo|Connection refused"
    r"|cannot start", re.I)
_UNAVAILABLE = re.compile(
    r"video (is )?(unavailable|not available)|video is no longer available|private video|has been removed"
    r"|been terminated|not available in your country|not made this video available|members-only"
    r"|confirm your age", re.I)


def classify(message):
    if _BLOCKED.search(message):
        return Blocked(message)
    if _UNAVAILABLE.search(message):
        return Unavailable(message)
    return YouTubeError(message)


@dataclass
class Song:
    file: Path
    title: str
    artist: str


class YouTube:
    def __init__(self, runtime):
        self.base = [runtime / "yt-dlp", "--ignore-config", "--no-update", "--socket-timeout", "30",
                     "--js-runtimes", f"deno:{runtime / 'deno'}"]

    def playlist(self, url):
        """[(video_id, title)] or an exception. Never a silently short or empty list."""
        r = run([*self.base, "--flat-playlist", "-J", "--", url], timeout=300)
        if not r.ok:
            raise classify(r.last_error())
        try:
            entries = json.loads(r.out)["entries"]
        except (ValueError, KeyError, TypeError):
            raise YouTubeError("yt-dlp returned an unreadable playlist")
        songs = [(e["id"], e.get("title") or e["id"]) for e in entries
                 if e and VIDEO_ID.fullmatch(e.get("id") or "")]
        if not songs:
            raise YouTubeError("playlist came back empty (is it still public?)")
        return songs

    def download(self, vid, folder, video=False):
        """Download one song into folder, check that it really plays, and tag it."""
        fmt = (["-f", "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b", "--merge-output-format", "mp4"]
               if video else
               # YouTube's own AAC needs no conversion, so nothing is lost to re-encoding.
               ["-f", "ba[ext=m4a]/ba/b", "-x", "--audio-format", "m4a"])
        r = run([*self.base, "--no-playlist", "--no-progress", "--retries", "5", "--fragment-retries", "5",
                 "--match-filters", "!is_live & !is_upcoming", *fmt, "--write-info-json",
                 "-o", str(folder / "%(id)s.%(ext)s"), "--", vid], timeout=3600)
        if not r.ok:
            raise classify(r.last_error())
        media = folder / f"{vid}.{'mp4' if video else 'm4a'}"
        info_file = folder / f"{vid}.info.json"
        if not media.exists() or not info_file.exists():
            raise YouTubeError("yt-dlp finished without producing a file")
        info = json.loads(info_file.read_text("utf-8"))
        verify(media, info.get("duration"))
        title, artist = clean_tags(info)
        final = folder / f"tagged{media.suffix}"
        r = run(["/usr/bin/ffmpeg", "-nostdin", "-v", "error", "-i", media, "-map", "0", "-c", "copy",
                 "-metadata", f"title={title}", "-metadata", f"artist={artist}",
                 "-metadata", f"comment=https://www.youtube.com/watch?v={vid}", final], timeout=300)
        if not r.ok:
            raise YouTubeError(f"tagging failed: {r.last_error()}")
        media.unlink()
        info_file.unlink()
        return Song(final, title, artist)


def verify(media, expected_seconds):
    """Decode the whole file. Catches truncated and corrupt downloads."""
    r = run(["/usr/bin/ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_name:format=duration", "-of", "json", media], timeout=60)
    try:
        data = json.loads(r.out)
        seconds = float(data["format"]["duration"])
        assert data["streams"]
    except (ValueError, KeyError, AssertionError):
        raise YouTubeError("downloaded file has no readable audio")
    if expected_seconds and seconds < expected_seconds - max(5, expected_seconds * 0.03):
        raise YouTubeError(f"download is cut short ({seconds:.0f}s of {expected_seconds:.0f}s)")
    r = run(["/usr/bin/ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", media,
             "-map", "0:a:0", "-f", "null", "-"], timeout=900)
    if not r.ok:
        raise YouTubeError(f"downloaded audio is damaged: {r.last_error()}")


_NOISE = re.compile(
    r"\s*[\(\[][^()\[\]]*\b(official|lyrics?|audio|video|visuali[sz]er|music video|fireplace|4k|hd|hq)\b"
    r"[^()\[\]]*[\)\]]", re.I)


def clean_tags(info):
    """Best (title, artist) from YouTube's data. beets improves on it when it finds a match."""
    if info.get("track") and (info.get("artist") or info.get("artists")):
        artist = info.get("artist") or ", ".join(info["artists"])
        return info["track"].strip(), artist.strip()
    raw = (info.get("title") or info["id"]).strip()
    title = _NOISE.sub("", raw).strip(" -–|") or raw
    channel = re.sub(r"( - Topic|VEVO)$", "", info.get("channel") or info.get("uploader") or "").strip()
    m = re.match(r"(.+?)\s+[-–—]\s+(.+)", title)
    if m:
        left, right = m[1].strip(), m[2].strip()
        # Some uploads are "Song - Artist". Trust the channel name to tell which is which.
        if channel and right.casefold() == channel.casefold():
            return left, right
        return right, left
    return title, channel or "Unknown Artist"
