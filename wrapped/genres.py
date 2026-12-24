"""Optional artist genres from MusicBrainz, cached in history.db."""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from . import names

URL = "https://musicbrainz.org/ws/2/artist"
AGENT = "jellyfin-wrapped/1.0"
KNOWN = {
    "hip hop": "Hip-hop", "rap": "Hip-hop", "trap": "Hip-hop", "pop rap": "Hip-hop",
    "r&b": "R&B", "contemporary r&b": "R&B", "alternative r&b": "R&B", "soul": "Soul",
    "pop": "Pop", "dance-pop": "Pop", "synth-pop": "Pop", "electropop": "Pop", "teen pop": "Pop",
    "rock": "Rock", "pop rock": "Rock", "alternative rock": "Rock", "classic rock": "Rock",
    "southern rock": "Rock", "hard rock": "Rock", "nu metal": "Metal", "metal": "Metal",
    "electronic": "Electronic", "house": "Electronic", "dance": "Electronic",
    "electro house": "Electronic", "jazz": "Jazz", "vocal jazz": "Jazz", "swing": "Jazz",
    "traditional pop": "Traditional pop", "easy listening": "Traditional pop",
    "christmas music": "Holiday", "classical": "Classical", "country": "Country",
    "folk": "Folk", "reggae": "Reggae", "latin": "Latin", "gospel": "Gospel",
}


def pick(result, artist):
    """Genres of the search result that really is this artist."""
    for found in result.get("artists", []):
        called = [found.get("name", "")] + [a.get("name", "") for a in found.get("aliases") or []]
        if int(found.get("score", 0)) >= 90 and names.fold(artist) in map(names.fold, called):
            scores = {}
            for tag in found.get("tags") or []:
                genre = KNOWN.get(tag.get("name", "").lower())
                if genre and tag.get("count", 0) > 0:
                    scores[genre] = scores.get(genre, 0) + tag["count"]
            if scores:
                return sorted(scores, key=lambda g: (-scores[g], g))[:2]
    return []


def _fetch(artist):
    quoted = artist.replace("\\", "\\\\").replace('"', '\\"')
    query = urllib.parse.urlencode({"query": f'artist:"{quoted}" OR alias:"{quoted}"', "fmt": "json", "limit": 5})
    request = urllib.request.Request(f"{URL}?{query}", headers={"User-Agent": AGENT})
    for wait in (3, 6, None):
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            # 503 means "slow down"; back off before asking again
            if error.code != 503 or wait is None:
                raise
            time.sleep(wait)


def breakdown(db, artist_counts, fetch=_fetch, limit=40, pause=1.1):
    """[(genre, share)] or None if too little of the listening can be classified."""
    top = artist_counts[:limit]
    scores, covered, failures = {}, 0, 0
    for artist, plays in top:
        row = db.execute("SELECT genres FROM genres WHERE artist=?", (artist,)).fetchone()
        if row:
            found = json.loads(row[0])
        elif failures >= 5:
            continue
        else:
            time.sleep(pause)
            try:
                found = pick(fetch(artist), artist)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                failures += 1
                continue
            failures = 0
            db.execute("INSERT OR REPLACE INTO genres VALUES (?,?)", (artist, json.dumps(found)))
        if found:
            covered += plays
            for genre, weight in zip(found, (1.0,) if len(found) == 1 else (0.7, 0.3)):
                scores[genre] = scores.get(genre, 0) + plays * weight
    total = sum(plays for _, plays in artist_counts)
    if not total or covered / total < 0.6 or len(scores) < 2:
        return None
    ranked = sorted(scores, key=lambda g: (-scores[g], g))[:5]
    return [(g, scores[g] / covered) for g in ranked]
