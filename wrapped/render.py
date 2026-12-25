"""Build the single self-contained story page. All tag text is escaped."""
import json
from datetime import date
from html import escape
from pathlib import Path

from . import stats

HERE = Path(__file__).parent
MONTHS = ("January February March April May June July August September October "
          "November December").split()
WEEKDAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()


def day_name(iso):
    d = date.fromisoformat(iso)
    return f"{d.day} {MONTHS[d.month - 1]}"


def number(n):
    return f"{n:,}"


def plural(n, word):
    return f"{number(n)} {word}{'' if n == 1 else 's'}"


def count(n):
    return f'<span data-count="{int(n)}">{number(int(n))}</span>'


def clock(hour):
    return f"{hour % 12 or 12}{'am' if hour < 12 else 'pm'}"


def e(text):
    return escape(str(text), quote=True)


def kicker(text):
    return f'<p class="kicker">{e(text)}</p>'


def heading(text, size=""):
    return f'<h2 class="{size}">{e(text)}</h2>'


def note(text):
    return f'<p class="note">{e(text)}</p>'


def body(text):
    return f'<p class="body">{text}</p>'


def huge(value, unit):
    size = "huge" if value < 10000 else "huge tight"
    return f'<div class="{size}">{count(value)}</div><p class="unit">{e(unit)}</p>'


def picture(data, cls="cover"):
    if data:
        return f'<img class="{cls}" alt="" src="{data}">'
    return f'<div class="{cls} blank" aria-hidden="true"></div>'


def ranking(rows):
    """rows: (image or None, title, subtitle, figure). Images only if any row has one."""
    pictures = any(r[0] for r in rows)
    out = []
    for i, (image, title, sub, figure) in enumerate(rows, 1):
        thumb = picture(image, "thumb") if pictures else ""
        out.append(f'<li style="--n:{i}"><b>{i}</b>{thumb}<span class="what"><strong>{e(title)}</strong>'
                   f'<small>{e(sub)}</small></span><em>{e(figure)}</em></li>')
    return f'<ol class="rank">{"".join(out)}</ol>'


def bars(values, labels, peak, cls):
    top = max(values) or 1
    cells = "".join(
        f'<div class="bar{" peak" if i == peak else ""}" style="--n:{i}">'
        f'<i style="height:{max(100 * v / top, 1.5):.1f}%"></i><span>{e(labels[i])}</span></div>'
        for i, v in enumerate(values))
    alt = ", ".join(f"{labels[i] or i}: {v}" for i, v in enumerate(values))
    return f'<div class="chart {cls}" role="img" aria-label="{e(alt)}">{cells}</div>'


def coverage(s, gaps=()):
    """(short label, honest sentence) for the period the figures really cover."""
    year = s["year"]
    span = f"{day_name(s['start'])} to {day_name(s['end'])} {year}"
    full = s["start"] <= f"{year}-01-07" and s["end"] >= f"{year}-12-24"
    text = f"Counted from {span}."
    if s["start"] > f"{year}-01-07":
        text = f"Play-by-play history begins {day_name(s['start'])}, so this covers {span}."
    if not full and s["end"] < f"{year}-12-31":
        text += " The year is not over in these numbers."
    for gap in gaps:
        start, _, end = gap.partition("..")
        if start <= f"{year}-12-31" and end >= f"{year}-01-01":
            text += f" Some plays between {day_name(start)} and {day_name(end)} were lost."
    return span, text


def build_slides(s, covers, genres=None, gaps=(), library_since=None):
    """[(name, theme, html, milliseconds)], leaving out what the data cannot support."""
    year = s["year"]
    span, period = coverage(s, gaps)
    out = []

    def add(name, theme, *parts, ms=7000):
        out.append((name, theme, "".join(p for p in parts if p), ms))

    def song_art(song, size=360):
        return (covers.song(song["key"], song["paths"], size)
                or covers.artist(song["artist"], size))

    add("opener", "tangerine",
        '<div class="disc spin" aria-hidden="true"><span>SIDE A</span></div>',
        kicker("Liner Notes"), f'<h1>Your {year},<br>played back</h1>',
        body(f"{count(s['streams'])} streams on your own server. Turn it up."),
        note(period), ms=6500)

    minutes = s["minutes"]
    hours = minutes / 60
    per_day = round(minutes / max(s["days"], 1))
    if hours >= 48:
        same = f"That is {hours / 24:.1f} days and nights without a break."
    elif hours >= 11.4:
        same = f"Enough to sit through the extended Lord of the Rings trilogy {hours / 11.4:.1f} times."
    else:
        same = f"That is {hours:.1f} hours."
    extra = ""
    if hours >= 48:
        extra = f"Or the extended Lord of the Rings trilogy, {hours / 11.4:.0f} times over."
    add("minutes", "ink", kicker("Time on the needle"), huge(minutes, "minutes of music"),
        body(e(same)), extra and body(e(extra)),
        body(f"On the {plural(s['days'], 'day')} you pressed play, that averaged "
             f"<b>{per_day} minutes</b> a day."), note(span))

    if s["songs"]:
        top = s["songs"][0]
        story = f"First in this year's log on <b>{day_name(top['first'])}</b>."
        if top["best_day_plays"] > 1:
            story += (f" Then on <b>{day_name(top['best_day'])}</b> you ran it "
                      f"{top['best_day_plays']} times in one day.")
        add("top-song", "cobalt", kicker("Your song of the year"), picture(song_art(top, 600), "hero"),
            heading(top["title"], "title"), f'<p class="by">{e(top["artist"])}</p>',
            f'<p class="stat">{count(top["plays"])} plays · {count(top["minutes"])} minutes</p>',
            body(story), ms=9000)
    if len(s["songs"]) >= 3:
        add("top-songs", "acid", kicker("The heavy rotation"), heading(f"Top {len(s['songs'])} songs"),
            ranking([(song_art(x, 160), x["title"], x["artist"], f"{x['plays']}×") for x in s["songs"]]),
            ms=9000)

    if s["artists"]:
        a = s["artists"][0]
        image = covers.artist(a["name"]) or song_art(a["top_song"], 480)
        share = round(100 * s["top_artist_share"])
        add("top-artist", "pink", kicker("Your number one artist"), picture(image, "hero round"),
            heading(a["name"], "title"),
            f'<p class="stat">{count(a["minutes"])} minutes · {plural(a["plays"], "play")}</p>',
            body(f"That is <b>{share}%</b> of every song you streamed, across "
                 f"{plural(a['songs'], 'different track')}."),
            body(f"Peak month: <b>{MONTHS[a['best_month'] - 1]}</b>, with "
                 f"{number(a['best_month_minutes'])} minutes. Go-to track: "
                 f"<b>{e(a['top_song']['title'])}</b>."), ms=9000)
    if len(s["artists"]) >= 3:
        add("top-artists", "ink", kicker("The line-up"), heading(f"Top {len(s['artists'])} artists"),
            ranking([(covers.artist(a["name"], 160) or song_art(a["top_song"], 160), a["name"],
                      f"{number(a['minutes'])} minutes", f"{a['plays']}×") for a in s["artists"]]),
            ms=9000)

    if s["albums"]:
        cards = "".join(
            f'<figure style="--n:{i}">{picture(covers.album(a["title"], a["paths"]))}'
            f'<figcaption><strong>{i}. {e(a["title"])}</strong>'
            f'<small>{e(a["artist"])} · {plural(a["plays"], "play")}</small></figcaption></figure>'
            for i, a in enumerate(s["albums"], 1))
        add("albums", "teal", kicker("Front to back"),
            heading("Top albums" if len(s["albums"]) > 1 else "Top album"),
            f'<div class="grid n{len(s["albums"])}">{cards}</div>', ms=9000)

    if genres:
        rows = "".join(
            f'<li style="--n:{i};--w:{share / genres[0][1]:.3f}"><span>{e(name)}</span>'
            f'<em>{share:.0%}</em><i></i></li>' for i, (name, share) in enumerate(genres))
        add("genres", "tangerine", kicker("The sound of it"), heading(f"Mostly {genres[0][0]}"),
            f'<ul class="meter">{rows}</ul>',
            note("Genres are estimated from MusicBrainz artist tags, not from your files."))

    add("variety", "cream", kicker("The crate"), huge(s["unique_songs"], "different songs"),
        body(f"from <b>{count(s['unique_artists'])}</b> different artists."),
        body(f"Your ten favourites alone took <b>{s['top10_share']:.0%}</b> of all your streams."))

    if s["streams"] >= 50:
        name, reason, clubs = stats.personality(s)
        badges = "".join(f'<li style="--n:{i}"><strong>{e(n)}</strong><small>{e(r)}</small></li>'
                         for i, (n, r) in enumerate(clubs))
        add("personality", "cobalt", kicker("Your listening personality"),
            f'<h1 class="persona">{e(name)}</h1>', body(e(reason)),
            badges and f'<p class="kicker sub">You also belong to</p><ul class="clubs">{badges}</ul>',
            ms=9000)

    if s["streams"] >= 20:
        peak = max(range(24), key=s["hours"].__getitem__)
        late = sum(s["hours"][h] for h in (0, 1, 2, 3))
        add("hours", "ink", kicker("Around the clock"), heading(f"{clock(peak)} was your hour"),
            bars(s["hours"], [clock(h) if h % 6 == 0 else "" for h in range(24)], peak, "hours"),
            body(f"<b>{count(s['hours'][peak])}</b> streams started between {clock(peak)} and "
                 f"{clock((peak + 1) % 24)}."),
            late and body(f"And {plural(late, 'stream')} came in between midnight and 4am."))
        best = max(range(7), key=s["weekdays"].__getitem__)
        quiet = min(range(7), key=s["weekdays"].__getitem__)
        add("weekdays", "acid", kicker("Day by day"), heading(f"{WEEKDAYS[best]}s hit hardest"),
            bars(s["weekdays"], [d[:3] for d in WEEKDAYS], best, "week"),
            body(f"<b>{count(s['weekdays'][best])}</b> streams on {WEEKDAYS[best]}s, against "
                 f"{number(s['weekdays'][quiet])} on {WEEKDAYS[quiet]}s."))

    big = s["big_day"]
    if big["song"] and len(s["months"]) and s["days"] >= 5:
        song = big["song"]
        add("big-day", "tangerine", kicker("Your biggest day"),
            f'<h1>{e(day_name(big["day"]))}</h1>', huge(big["minutes"], "minutes in a single day"),
            body(f"{plural(big['streams'], 'stream')}, with <b>{e(song['title'])}</b> by "
                 f"{e(song['artist'])} leading" + (f" at {song['plays']} plays." if song["plays"] > 1
                                                    else ".")))

    length, first, last = s["streak"]
    if length >= 3:
        add("streak", "teal", kicker("On repeat, daily"), huge(length, "days in a row"),
            body(f"From <b>{day_name(first)}</b> to <b>{day_name(last)}</b> you did not miss a day."))

    if s["discoveries"]:
        found = s["discoveries"]
        since = f" since {month_year(library_since)}" if library_since else " before"
        add("discoveries", "pink", kicker("New to your ears"),
            heading(f"{len(found)} new {'song' if len(found) == 1 else 'songs'} stuck"),
            ranking([(song_art(x, 160), x["title"], (f"{x['artist']} · " if x["artist"] != "Unknown artist" else "")
                      + f"from {day_name(x['first'])}",
                      f"{x['plays']}×") for x in found[:4]]),
            note(f"Played 3 or more times, with no earlier play counted on this server{since}."),
            ms=9000)

    if s["skips"]:
        k = s["skips"]
        add("skips", "cream", kicker("Not today"),
            picture(song_art(k), "hero small struck"),
            heading(k["title"], "title"), f'<p class="by">{e(k["artist"])}</p>',
            body(f"Started {k['starts']} times, abandoned inside 30 seconds "
                 f"<b>{k['skips']}</b> of them. Your most skipped song."))

    if len(s["months"]) >= 2:
        many = len(s["months"]) > 6   # one line per month, no pictures
        rows = "".join(
            f'<li style="--n:{i}">{"" if many else picture(song_art(m["song"], 160), "thumb")}'
            f'<span class="what"><b>{MONTHS[m["month"] - 1][:3 if many else None]}</b><strong>{e(m["song"]["title"])}</strong>'
            f'<small>{e(m["song"]["artist"])}</small></span>'
            f'<em>{number(m["minutes"])}<small>min</small></em></li>'
            for i, m in enumerate(s["months"]))
        partial = []
        if not s["start"].endswith("-01"):
            partial.append(f"{MONTHS[s['months'][0]['month'] - 1]} counts from {day_name(s['start'])}.")
        if s["end"] < f"{year}-12-31":
            partial.append(f"{MONTHS[s['months'][-1]['month'] - 1]} runs to {day_name(s['end'])}.")
        add("months", "ink", kicker("Month by month"), heading("How it went"),
            f'<ol class="rank months{" many" if many else ""}">{rows}</ol>',
            note(" ".join(partial)), ms=10000)

    life = s["lifetime"]
    if life and s["start"] > f"{year}-01-31":
        since = month_year(library_since) if library_since else "the server began"
        add("lifetime", "cream", kicker(f"All time, not just {year}"),
            heading(f"Since {since}"),
            body(f"Jellyfin's own play counter, which has no dates, stands at "
                 f"<b>{count(life['total'])}</b> plays. Its all-time favourites:"),
            ranking([(None, t, a, f"{n}×") for t, a, n in life["songs"]]),
            note(f"Lifetime counts as of {day_name(life['as_of'])} {life['as_of'][:4]}. "
                 f"They are not {year} figures."), ms=10000)

    out.append(("summary", "cobalt",
                f'<p class="kicker">Liner Notes {year}</p><canvas id="card" width="1080" height="1920" '
                f'role="img" aria-label="Summary card"></canvas><div class="actions">'
                f'<button id="save" type="button">Save image</button>'
                f'<button id="again" type="button">Play again</button></div>', 0))
    return out


def month_year(iso):
    return f"{MONTHS[int(iso[5:7]) - 1]} {iso[:4]}"


def card_data(s, covers, slides):
    top = s["artists"][0] if s["artists"] else None
    image = None
    if top:
        image = covers.artist(top["name"]) or covers.song(top["top_song"]["key"],
                                                          top["top_song"]["paths"], 480)
    persona = stats.personality(s)[0] if any(x[0] == "personality" for x in slides) else ""
    return {"year": s["year"], "minutes": number(s["minutes"]), "image": image,
            "songs": [x["title"] for x in s["songs"]],
            "artists": [a["name"] for a in s["artists"]],
            "persona": persona, "period": coverage(s)[0]}


POLICY = """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data: blob:; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
"""
ABOUT = """<meta name="claude:search" content="A yearly music recap in the style of a phone story: full-screen, colourful slides with top songs, artists, albums, minutes listened and listening habits. Tap to move on, tap the left side to go back, and save the summary card at the end.">"""


def page(s, covers, genres=None, gaps=(), library_since=None, web=False):
    """web: for a claude.ai page, which brings its own content policy."""
    policy, about = ("", ABOUT) if web else (POLICY, "")
    slides = build_slides(s, covers, genres, gaps, library_since)
    sections = "".join(
        f'<section class="slide t-{theme}" data-name="{name}" data-ms="{ms}" '
        f'aria-label="{name.replace("-", " ")}"><div class="content">{html}</div></section>'
        for name, theme, html, ms in slides)
    data = json.dumps(card_data(s, covers, slides)).replace("<", "\\u003c")
    css = (HERE / "page.css").read_text()
    js = (HERE / "page.js").read_text()
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
{policy}<title>Liner Notes {s['year']}</title>{about}<style>{css}</style></head>
<body><main id="stage"><div id="bars" aria-hidden="true"></div>{sections}
<div id="paused" aria-hidden="true">paused</div></main>
<script type="application/json" id="data">{data}</script><script>{js}</script></body></html>
"""
