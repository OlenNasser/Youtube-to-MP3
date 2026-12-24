"""Album lookups on YouTube Music. Runs inside the runtime environment, prints JSON.

  resolve VIDEO_ID     the album a song belongs to
  album BROWSE_ID      everything about one album
  playlist OLAK_ID     the album behind an album link
"""

import json
import re
import sys

from ytmusicapi import YTMusic


def key(text):
    text = re.sub(r"[(\[].*?[)\]]", " ", (text or "").casefold())
    return " ".join(re.findall(r"\w+", text))


def resolve(y, vid):
    song = y.get_watch_playlist(videoId=vid, limit=1)["tracks"][0]
    title, artists = song.get("title") or "", [a["name"] for a in song.get("artists") or []]
    ids = [song["album"]["id"]] if (song.get("album") or {}).get("id") else []
    if not ids or y.get_album(ids[0]).get("type") == "Single":
        # Official videos name no album, and singles are not what anyone means by "the album".
        for r in y.search(" ".join([*artists[:1], title]), filter="songs", limit=20):
            same = key(r["title"]) and key(r["title"]) in key(title)
            by = {key(a["name"]) for a in r.get("artists") or []}
            if same and by & set(map(key, artists)) and (r.get("album") or {}).get("id"):
                if r["album"]["id"] not in ids:
                    ids.append(r["album"]["id"])
    best = next((i for i in ids[:6] if y.get_album(i).get("type") == "Album"), ids[0] if ids else None)
    return {"title": title, "artists": artists, "album": best}


def album(y, browse_id):
    a = y.get_album(browse_id)
    cover = max(a.get("thumbnails") or [{}], key=lambda t: t.get("width", 0)).get("url")
    return {
        "id": browse_id, "title": a["title"], "artists": [x["name"] for x in a.get("artists") or []],
        "year": a.get("year"), "type": a.get("type"), "playlist": a.get("audioPlaylistId"), "cover": cover,
        "tracks": [{"id": t.get("videoId"), "title": t["title"],
                    "artists": [x["name"] for x in t.get("artists") or []]} for t in a["tracks"]],
    }


def playlist(y, pid):
    found = y.get_album_browse_id(pid)
    if not found:
        raise ValueError("video is no longer available: that link does not lead to an album")
    return {"album": found}


if __name__ == "__main__":
    try:
        out = {"resolve": resolve, "album": album, "playlist": playlist}[sys.argv[1]](YTMusic(), sys.argv[2])
    except Exception as e:
        sys.exit(f"ERROR: {type(e).__name__}: {e}")
    print(json.dumps(out))
