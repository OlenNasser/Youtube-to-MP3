"""Everything the report says, computed from history.db rows."""
from collections import Counter, defaultdict
from datetime import date, timedelta

from . import names

STREAM_SECONDS = 30
UNKNOWN_LENGTH_CAP = 600


class Play:
    __slots__ = ("started", "day", "month", "hour", "weekday", "seconds", "counted",
                 "skipped", "resolved", "key", "artist", "title", "album", "album_artist", "path")


def prepare(rows):
    """Clean raw history rows into plays with clamped durations and stable names."""
    resolved = [names.resolve(r["artist"], r["album_artist"], r["title"], r["path"]) for r in rows]
    lengths = {}
    artists_by_title = defaultdict(Counter)
    for row, (artist, title) in zip(rows, resolved):
        key = names.song_key(artist, title)
        if row["length"]:
            lengths[key] = max(row["length"], lengths.get(key, 0))
        if artist:
            artists_by_title[key[1]][artist] += 1
    plays = []
    for row, (artist, title) in zip(rows, resolved):
        # Only for songs gone from the library: an untagged file with the same
        # title as a tagged one is often a different recording.
        if not artist and not row["resolved"]:
            owners = artists_by_title.get(names.fold(title))
            if owners and len(owners) == 1:
                artist = next(iter(owners))
        play = Play()
        play.key = names.song_key(artist, title)
        length = row["length"] or lengths.get(play.key)
        play.seconds = min(max(row["duration"] or 0, 0), length or UNKNOWN_LENGTH_CAP)
        play.counted = play.seconds >= STREAM_SECONDS
        play.skipped = play.seconds < STREAM_SECONDS and (length or 0) > 60
        play.resolved = bool(row["resolved"])
        play.started = row["started"]
        play.day = row["started"][:10]
        play.month = int(row["started"][5:7])
        play.hour = int(row["started"][11:13])
        play.weekday = date.fromisoformat(play.day).weekday()
        play.artist, play.title, play.path = artist, title, row["path"] or ""
        album = names.known(row["album"])
        if not album:
            album = names.folder_parts(play.path)[1]
        play.album = album
        play.album_artist = names.primary_artist(row["album_artist"] or "", "") or artist
        plays.append(play)
    plays.sort(key=lambda p: p.started)
    return plays


def _ranked(groups, limit):
    """Rank {key: [plays]} by counted streams, then time."""
    out = []
    for key, items in groups.items():
        counted = [p for p in items if p.counted]
        if counted:
            out.append((len(counted), sum(p.seconds for p in items), key, items))
    out.sort(key=lambda g: (-g[0], -g[1], str(g[2])))
    return out[:limit]


def _group(plays, key):
    groups = defaultdict(list)
    for play in plays:
        k = key(play)
        if k:
            groups[k].append(play)
    return groups


def _common(items, attr):
    return Counter(getattr(p, attr) for p in items if getattr(p, attr)).most_common(1)


def _song(entry):
    count, seconds, _, items = entry
    counted = [p for p in items if p.counted]
    days = Counter(p.day for p in counted)
    best_day, best_count = max(days.items(), key=lambda d: (d[1], d[0]))
    album = _common(items, "album")
    return {"title": _common(items, "title")[0][0],
            "artist": (_common(items, "artist") or [("Unknown artist", 0)])[0][0],
            "album": album[0][0] if album else "",
            "plays": count, "minutes": round(seconds / 60),
            "first": counted[0].day, "best_day": best_day, "best_day_plays": best_count,
            "paths": [p for p, _ in Counter(p.path for p in items if p.path).most_common()],
            "key": items[0].key}


def streak(days):
    """(length, first, last) of the longest run of consecutive dates."""
    best = (0, None, None)
    run_start = previous = None
    for day in sorted(set(days)):
        current = date.fromisoformat(day)
        if previous is None or current - previous != timedelta(days=1):
            run_start = current
        previous = current
        length = (current - run_start).days + 1
        if length > best[0]:
            best = (length, run_start.isoformat(), current.isoformat())
    return best


def _discoveries(year, plays, earlier, snapshots):
    """Songs heard for the first time this year, judged against lifetime counts."""
    before_year = [day for day in snapshots if day < f"{year}-01-01"]
    heard = {p.key for p in earlier if p.counted}
    # A play of a song no longer in the library cannot be matched to old counts.
    current = [p for p in plays if p.counted and p.resolved]
    if before_year:
        base_day = max(before_year)
        logged = Counter()
    else:
        if not snapshots:
            return []
        base_day = min(snapshots)
        logged = Counter(p.key for p in plays if p.day <= base_day)
    base = Counter()
    for row in snapshots[base_day]:
        artist, title = names.resolve(row["artist"], row["album_artist"], row["title"], row["path"])
        base[names.song_key(artist, title)] += row["plays"] or 0
    groups = _group(current, lambda p: p.key if p.key not in heard and base[p.key] <= logged[p.key]
                    else None)
    return [_song(g) for g in _ranked(groups, len(groups)) if g[0] >= 3]


def _lifetime(snapshots, year):
    days = [d for d in snapshots if d <= f"{year}-12-31"]
    if not days:
        return None
    songs, artists, label = Counter(), Counter(), {}
    for row in snapshots[max(days)]:
        artist, title = names.resolve(row["artist"], row["album_artist"], row["title"], row["path"])
        key = names.song_key(artist, title)
        songs[key] += row["plays"] or 0
        label[key] = (title, artist or "Unknown artist")
        if artist:
            artists[artist] += row["plays"] or 0
    if not sum(songs.values()):
        return None
    return {"as_of": max(days), "total": sum(songs.values()),
            "songs": [(*label[k], n) for k, n in songs.most_common(5)],
            "artists": artists.most_common(3)}


def compute(year, rows, snapshots=None):
    """rows: history rows of every year. snapshots: {day: [snapshot rows]}."""
    snapshots = snapshots or {}
    users = Counter()
    for row in rows:
        if row["started"].startswith(str(year)):
            users[row["user_id"]] += max(row["duration"] or 0, 1)
    if not users:
        return None
    user = users.most_common(1)[0][0]
    every = prepare([r for r in rows if r["user_id"] == user])
    plays = [p for p in every if p.day.startswith(str(year))]
    counted = [p for p in plays if p.counted]
    if not counted:
        return None
    seconds = sum(p.seconds for p in plays)

    songs = [_song(e) for e in _ranked(_group(plays, lambda p: p.key), 5)]
    artists = []
    ranked_artists = _ranked(_group(plays, lambda p: names.fold(p.artist) if p.artist else None), 10**6)
    for count, secs, _, items in ranked_artists[:5]:
        months = Counter()
        for p in items:
            months[p.month] += p.seconds
        month = max(months, key=months.get)
        top = _ranked(_group(items, lambda p: p.key), 1)[0]
        artists.append({"name": _common(items, "artist")[0][0], "plays": count,
                        "minutes": round(secs / 60), "best_month": month,
                        "best_month_minutes": round(months[month] / 60),
                        "songs": len({p.key for p in items if p.counted}),
                        "top_song": _song(top)})

    album_groups = _group(plays, lambda p: (names.fold(p.album_artist), names.fold(p.album))
                          if p.album and p.album_artist else None)
    albums = []
    for count, secs, _, items in _ranked(album_groups, len(album_groups)):
        distinct = len({p.key for p in items if p.counted})
        # A "single" or one repeated track is a song, not an album.
        if distinct >= 3:
            albums.append({"title": _common(items, "album")[0][0],
                           "artist": _common(items, "album_artist")[0][0],
                           "plays": count, "minutes": round(secs / 60), "songs": distinct,
                           "paths": [p for p, _ in Counter(p.path for p in items if p.path).most_common()]})
        if len(albums) == 4:
            break

    hours, weekdays = [0] * 24, [0] * 7
    day_seconds, month_plays = Counter(), _group(plays, lambda p: p.month)
    for p in counted:
        hours[p.hour] += 1
        weekdays[p.weekday] += 1
    for p in plays:
        day_seconds[p.day] += p.seconds
    big_day = max(day_seconds, key=day_seconds.get)
    big = [p for p in counted if p.day == big_day]
    big_song = _song(_ranked(_group(big, lambda p: p.key), 1)[0]) if big else None

    months = []
    for month in sorted(month_plays):
        items = month_plays[month]
        top = _ranked(_group(items, lambda p: p.key), 1)
        who = _ranked(_group(items, lambda p: p.artist or None), 1)
        if top:
            months.append({"month": month, "minutes": round(sum(p.seconds for p in items) / 60),
                           "song": _song(top[0]), "artist": who[0][2] if who else ""})

    skips = None
    skip_groups = _group(plays, lambda p: p.key)
    candidates = []
    for items in skip_groups.values():
        n = sum(p.skipped for p in items)
        if n >= 3 and n / len(items) >= 0.5:
            candidates.append((n, n / len(items), items))
    if candidates:
        n, _, items = max(candidates, key=lambda c: (c[0], c[1]))
        skips = {"title": _common(items, "title")[0][0],
                 "artist": (_common(items, "artist") or [("Unknown artist", 0)])[0][0],
                 "skips": n, "starts": len(items),
                 "paths": [p.path for p in items if p.path][:1], "key": items[0].key}

    song_counts = Counter(p.key for p in counted)
    listened_days = {p.day for p in counted}
    return {
        "year": year, "start": plays[0].day, "end": plays[-1].day,
        "seconds": seconds, "minutes": round(seconds / 60),
        "streams": len(counted), "starts": len(plays),
        "unique_songs": len(song_counts), "unique_artists": len(ranked_artists),
        "no_artist_streams": sum(1 for p in counted if not p.artist),
        "days": len(listened_days),
        "songs": songs, "artists": artists, "albums": albums,
        "artist_counts": [(_common(e[3], "artist")[0][0], e[0]) for e in ranked_artists],
        "hours": hours, "weekdays": weekdays,
        "big_day": {"day": big_day, "minutes": round(day_seconds[big_day] / 60),
                    "streams": len(big), "song": big_song},
        "streak": streak(listened_days), "months": months, "skips": skips,
        "discoveries": _discoveries(year, plays, [p for p in every if p.day < f"{year}-01-01"],
                                    snapshots),
        "lifetime": _lifetime(snapshots, year),
        "top10_share": sum(n for _, n in song_counts.most_common(10)) / len(counted),
        "top_artist_share": artists[0]["plays"] / len(counted) if artists else 0,
    }


def personality(s):
    """(name, reason, [(club, reason)]) from measured habits only."""
    streams = s["streams"]
    night = sum(s["hours"][h] for h in (22, 23, 0, 1, 2, 3)) / streams
    morning = sum(s["hours"][5:11]) / streams
    weekend = sum(s["weekdays"][5:]) / streams
    variety = s["unique_songs"] / streams
    top = s["artists"][0] if s["artists"] else None

    traits = []   # (strength above its threshold, name, reason)
    if top and s["top_artist_share"] >= 0.2:
        traits.append((s["top_artist_share"] / 0.2, "The Devotee",
                       f"{s['top_artist_share']:.0%} of your streams went to {top['name'].rstrip('.')}."))
    if s["top10_share"] >= 0.25:
        traits.append((s["top10_share"] / 0.25, "The Repeater",
                       f"Just ten songs make up {s['top10_share']:.0%} of everything you played."))
    if variety >= 0.4:
        traits.append((variety / 0.4, "The Crate Digger",
                       f"{s['unique_songs']} different songs across {streams} streams."))
    if night >= 0.25:
        traits.append((night / 0.25, "The Night Shift",
                       f"{night:.0%} of your listening happened between 10pm and 4am."))
    if morning >= 0.3:
        traits.append((morning / 0.3, "The Early Set",
                       f"{morning:.0%} of your listening happened before 11am."))
    if traits:
        _, name, reason = max(traits)
    else:
        name, reason = "The All-Rounder", "No single habit takes over: a bit of everything, any time."
    clubs = [(n, r) for _, n, r in sorted(traits, reverse=True) if n != name]
    if weekend >= 0.36:
        clubs.append(("Weekend Side", f"{weekend:.0%} of streams landed on Saturday or Sunday."))
    if s["skips"] is None and s["starts"] and streams / s["starts"] >= 0.85:
        clubs.append(("Lets It Play", f"{streams / s['starts']:.0%} of songs got past 30 seconds."))
    if s["streak"][0] >= 7:
        clubs.append(("Daily Habit", f"{s['streak'][0]} days in a row with music."))
    return name, reason, clubs[:3]
