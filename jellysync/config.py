"""Load and check config.toml. Mistakes are reported by name, before any work starts."""

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class ConfigError(Exception):
    pass


@dataclass
class Playlist:
    name: str
    url: str
    mode: str              # "beets", "folder", "albums", or internally "album"
    folder: Path = None    # for mode "folder"


@dataclass
class Mirror:
    host: str
    user: str
    key: Path
    remote_dir: str
    min_files: int = 100
    max_delete: int = 50


@dataclass
class Config:
    music_dir: Path
    staging_dir: Path
    state_dir: Path
    playlists: list
    mirror: Mirror = None
    min_free_gb: float = 5.0
    beets_match_threshold: float = 0.15
    jellyfin_db: Path = None
    notify_command: list = field(default_factory=list)
    discord_webhook: str = field(default="", repr=False)  # secret
    lyrics: bool = True
    history: bool = True
    recap_dir: Path = None
    beet: str = "/usr/bin/beet"
    artist_folders: dict = field(default_factory=dict)

    @property
    def work_dir(self):
        # On the same filesystem as the music, but outside every Jellyfin library,
        # so a half-finished song can never show up in Jellyfin.
        return self.staging_dir / ".jellysync-work"

    @property
    def runtime(self):
        return self.state_dir / "runtime" / "current" / "bin"


def _take(table, where, required, optional=()):
    unknown = set(table) - set(required) - set(optional)
    if unknown:
        raise ConfigError(f"{where}: unknown setting(s): {', '.join(sorted(unknown))}")
    missing = [k for k in required if k not in table]
    if missing:
        raise ConfigError(f"{where}: missing setting(s): {', '.join(missing)}")
    return table


def _path(value, where):
    p = Path(os.path.expanduser(value))
    if not p.is_absolute():
        raise ConfigError(f"{where}: must be an absolute path, got {value!r}")
    return p


def _folders(table):
    for artist, folder in table.items():
        if not isinstance(folder, str) or "/" in folder or folder.strip(". ") == "":
            raise ConfigError(f"[artist_folders]: {artist!r} needs a plain folder name")
    return table


def load(path=None):
    path = Path(path or os.environ.get("JELLYSYNC_CONFIG") or ROOT / "config.toml")
    try:
        raw = tomllib.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"no config file at {path} (copy config.example.toml)")
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}")

    _take(raw, "config", ("paths", "playlist"), ("mirror", "options", "artist_folders"))
    paths = _take(raw["paths"], "[paths]", ("music", "staging", "state"), ("jellyfin_db",))
    opts = _take(raw.get("options", {}), "[options]", (),
                 ("min_free_gb", "beets_match_threshold", "notify_command", "discord_webhook", "beet", "lyrics", "history",
                  "recap_dir"))
    if "recap_dir" in opts:
        opts["recap_dir"] = _path(opts["recap_dir"], "options.recap_dir")
    if not re.fullmatch(r"(https://(\w+\.)?discord(app)?\.com/api/webhooks/\d+/[\w-]+)?",
                        str(opts.get("discord_webhook", ""))):
        raise ConfigError("options.discord_webhook: not a Discord webhook address")  # without showing it
    music = _path(paths["music"], "paths.music")

    playlists = []
    for i, p in enumerate(raw["playlist"], 1):
        where = f"[[playlist]] #{i}"
        _take(p, where, ("name", "url", "mode"), ("folder",))
        if p["mode"] not in ("beets", "folder", "albums"):
            raise ConfigError(f'{where}: mode must be "beets", "folder" or "albums"')
        if not re.search(r"[?&]list=[\w-]+", p["url"]):
            raise ConfigError(f"{where}: url has no list=... playlist id")
        folder = None
        if p["mode"] == "folder":
            if "folder" not in p:
                raise ConfigError(f'{where}: mode "folder" needs a folder')
            folder = _path(p["folder"], f"{where} folder")
            if music not in folder.parents:
                raise ConfigError(f"{where}: folder must be inside {music}")
        playlists.append(Playlist(p["name"], p["url"], p["mode"], folder))
    names = [p.name for p in playlists]
    if len(set(names)) != len(names):
        raise ConfigError("playlist names must be unique")

    mirror = None
    if "mirror" in raw:
        m = _take(raw["mirror"], "[mirror]", ("host", "user", "key", "remote_dir"),
                  ("min_files", "max_delete"))
        if not re.fullmatch(r"/[\w./-]*[\w]/?", m["remote_dir"]):
            raise ConfigError("[mirror]: remote_dir must be a plain absolute path, not /")
        for k in ("host", "user"):
            if not re.fullmatch(r"\w[\w.:-]*", m[k]):
                raise ConfigError(f"[mirror]: {k} looks wrong: {m[k]!r}")
        mirror = Mirror(m["host"], m["user"], _path(m["key"], "mirror.key"),
                        m["remote_dir"].rstrip("/") + "/",
                        m.get("min_files", 100), m.get("max_delete", 50))

    return Config(
        music_dir=music,
        staging_dir=_path(paths["staging"], "paths.staging"),
        state_dir=_path(paths["state"], "paths.state"),
        playlists=playlists, mirror=mirror,
        jellyfin_db=_path(paths["jellyfin_db"], "paths.jellyfin_db") if "jellyfin_db" in paths else None,
        artist_folders=_folders(raw.get("artist_folders", {})),
        **opts,
    )
