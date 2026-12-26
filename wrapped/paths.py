"""Where things live. Environment variables override the defaults (used by tests)."""
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Paths:
    jellyfin: Path = Path("/var/lib/jellyfin")
    state: Path = Path.home() / ".local/state/jellysync/wrapped"

    @property
    def playback_db(self):
        return self.jellyfin / "data/playback_reporting.db"

    @property
    def library_db(self):
        return self.jellyfin / "data/jellyfin.db"

    @property
    def metadata(self):
        return self.jellyfin / "metadata"

    @property
    def history(self):
        return self.state / "history.db"

    @property
    def seed(self):
        return self.state / "seed"

    @property
    def reports(self):
        return self.state / "reports"


def from_env():
    paths = Paths()
    if os.environ.get("WRAPPED_JELLYFIN"):
        paths.jellyfin = Path(os.environ["WRAPPED_JELLYFIN"])
    if os.environ.get("WRAPPED_STATE"):
        paths.state = Path(os.environ["WRAPPED_STATE"])
    return paths
