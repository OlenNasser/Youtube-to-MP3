"""Keep yt-dlp current. YouTube changes often, and an old yt-dlp is the usual cause of failures.

Each update is a fresh environment. It replaces the working one only after it has proved
itself against YouTube, and the previous one is kept for `jellysync update --rollback`.
"""

import os
import shutil
import sys
import time
from pathlib import Path

from .proc import run
from .youtube import YouTube, YouTubeError

PACKAGES = ["pip", "yt-dlp[default,deno]", "ytmusicapi"]
MAX_AGE = 7 * 86400


def due(store):
    last = store.get("updated_at", 0)
    age = time.time() - last
    return age > MAX_AGE or (store.get("want_update") and age > 12 * 3600)


def update(cfg, store, log, pip=None):
    base = cfg.state_dir / "runtime"
    base.mkdir(parents=True, exist_ok=True)
    new = base / time.strftime("venv-%Y%m%d%H%M%S")
    installer = [pip] if pip else [cfg.runtime / "python", "-m", "pip"]
    try:
        _must(run([sys.executable, "-m", "venv", "--without-pip", new], timeout=120))
        _must(run([*installer, "--python", new / "bin" / "python", "install", "-q", "--no-input",
                   "--disable-pip-version-check", *PACKAGES], timeout=900))
        _prove(cfg, new / "bin")
    except BaseException:
        shutil.rmtree(new, ignore_errors=True)
        raise
    old = _current(base)
    _point(base, new)
    version = run([new / "bin" / "yt-dlp", "--version"], timeout=60).out.strip()
    store.put("updated_at", time.time())
    store.put("want_update", False)
    log(f"update: now using yt-dlp {version}")
    for d in base.glob("venv-*"):
        if d not in (new, old):
            shutil.rmtree(d, ignore_errors=True)


def rollback(cfg, log):
    base = cfg.state_dir / "runtime"
    others = sorted(d for d in base.glob("venv-*") if d != _current(base))
    if not others:
        raise YouTubeError("there is no earlier version to go back to")
    _point(base, others[-1])
    log(f"update: went back to {others[-1].name}")


def _prove(cfg, bin_dir):
    """The new version must read a playlist and resolve at least one of its songs."""
    yt = YouTube(bin_dir)
    songs = yt.playlist(cfg.playlists[0].url)
    for vid, _ in songs[:4]:
        r = run([*yt.base, "--no-playlist", "--simulate", "-f", "ba", "--", vid], timeout=120)
        if r.ok:
            return
    raise YouTubeError(f"new yt-dlp failed its test: {r.last_error()}")


def _current(base):
    link = base / "current"
    return base / os.readlink(link) if link.is_symlink() else None


def _point(base, target):
    tmp = base / "current.new"
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(Path(target).name)
    os.replace(tmp, base / "current")  # atomic


def _must(r):
    if not r.ok:
        raise YouTubeError(f"update failed: {r.last_error()}")
