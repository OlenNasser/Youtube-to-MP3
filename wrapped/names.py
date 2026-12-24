"""Turning messy tags and file names into stable song, artist and album names."""
import re
import unicodedata

ALIASES = {"ye": "Kanye West", "kanye": "Kanye West", "donda": "Kanye West",
           "kanye west ye": "Kanye West", "ye kanye west": "Kanye West",
           "kanye west (ye)": "Kanye West", "ye (kanye west)": "Kanye West"}
GENERIC_FOLDERS = {"christmas", "classical", "compilations", "non-album", "temp", "music"}

_JUNK = (r"(?:official|lyrics?|audio|video|visuali[sz]er|remaster(?:ed)?|hd|hq|4k|full song|"
         r"explicit|uncensored|high quality|reupload)")
_BRACKET_JUNK = re.compile(rf"\s*[\(\[][^()\[\]]*\b{_JUNK}\b[^()\[\]]*[\)\]]", re.I)
_FEAT_BRACKET = re.compile(r"\s*[\(\[]\s*(?:feat\.?|ft\.?|featuring)\s[^)\]]*[\)\]]", re.I)
_FEAT_TAIL = re.compile(r"\s+(?:feat\.?|ft\.?|featuring|with)\s.*$", re.I)


def fold(text):
    """Comparison form: no case, accents or punctuation."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    plain = " ".join(re.sub(r"[^\w$]+", " ", text).split())
    return plain or " ".join(text.split())


def known(text):
    text = (text or "").strip()
    return "" if text in ("Not Known", "Unknown", "Various Artists") else text


def parse_item_name(name):
    """Split the plugin's "Artist - Title (Album)" into (artist, title, album)."""
    name = (name or "").strip()
    album = ""
    if name.endswith(")"):
        depth = 0
        for i in range(len(name) - 1, -1, -1):
            depth += {")": 1, "(": -1}.get(name[i], 0)
            if depth == 0:
                if i > 0:
                    album, name = name[i + 1:-1], name[:i].rstrip()
                break
    artist, sep, title = name.partition(" - ")
    if not sep:
        artist, title = "", name
    return known(artist), title.strip(), known(album)


def primary_artist(artist, album_artist=""):
    """The one artist a play is credited to."""
    artist = known((artist or "").split("|")[0])
    album_artist = known((album_artist or "").split("|")[0])
    if album_artist and artist.casefold().startswith(album_artist.casefold()):
        artist = album_artist
    artist = _FEAT_TAIL.sub("", artist or album_artist).strip()
    return ALIASES.get(artist.casefold(), artist)


def folder_parts(path):
    """(artist folder, album folder) from .../music/Artist/Album/file."""
    parts = (path or "").split("/")
    if "music" not in parts:
        return "", ""
    rest = parts[parts.index("music") + 1:-1]
    if rest and rest[0].casefold() == "non-album":
        return (rest[1] if len(rest) > 1 else ""), ""
    if not rest or rest[0].casefold() in GENERIC_FOLDERS:
        return "", ""
    return rest[0], (rest[1] if len(rest) > 1 else "")


def clean_title(title, artist=""):
    title = (title or "").strip()
    title = re.sub(r"\.(wmv|mp3|m4a|flac|webm)$", "", title, flags=re.I)
    title = _BRACKET_JUNK.sub("", title)
    title = re.sub(r"\s*\|\s*BULLY.*$", "", title)
    if artist:
        names = [artist] + [k for k, v in ALIASES.items() if v == artist]
        for name in sorted(names, key=len, reverse=True):
            stripped = re.sub(rf"^{re.escape(name)}(?:\s*\([^)]*\))?\s*(?:[-–:]\s*|\s{{2,}})",
                              "", title, flags=re.I)
            if stripped != title and stripped.strip():
                title = stripped
                break
    return title.strip().strip('"“”').strip() or "Untitled"


def resolve(artist, album_artist, title, path=""):
    """(display artist, display title); the artist is "" when it cannot be told."""
    who = primary_artist(artist, album_artist)
    title = (title or "").strip()
    if not who:
        folder = folder_parts(path)[0]
        folder = ALIASES.get(folder.casefold(), folder)
        head, sep, _ = title.partition(" - ")
        if folder:
            who = folder
        elif sep:
            who = primary_artist(head)
        # "Artist, Guest - Title" inside that artist's folder
        if who and sep and fold(who) in fold(head):
            title = title.partition(" - ")[2]
    return who, clean_title(title, who)


def song_key(artist, title):
    title = _FEAT_BRACKET.sub("", title)
    title = re.sub(r"\s+(?:feat\.?|ft\.?|featuring)\s.*$", "", title, flags=re.I)
    return fold(artist), fold(title)
