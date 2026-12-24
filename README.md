# jellysync

Keeps YouTube playlists in a Jellyfin music library, by itself.

Every 10 minutes it reads each playlist, downloads the songs it does not have, checks that
each file really plays, tags it, and files it in the folders Jellyfin already watches.

## Everyday use

| Command | What it does |
|---|---|
| `./jellysync.sh status` | Is everything working? What is still waiting? |
| `./jellysync.sh get` | Download one video or playlist (asks for the details) |
| `./jellysync.sh get URL --video --to ~/Videos` | The same, without questions |
| `./jellysync.sh retry` | Try failed songs again on the next pass |
| `./jellysync.sh update --rollback` | Go back to the previous yt-dlp |

Settings are in `config.toml` (see `config.example.toml`). To add a playlist, add a
`[[playlist]]` section; the next pass picks it up.

Logs: `journalctl -u jellysync -u jellysync-mirror -u jellysync-update`

## Installing

    cp config.example.toml config.toml      # then edit it
    ./jellysync.sh update --force           # add --pip PATH if no environment exists yet
    sudo deploy/install.sh                  # stops the old services, starts the new ones
    sudo deploy/rollback.sh                 # goes back to the old services

Needs Python 3.11+, ffmpeg, beets, rsync. The unit files name the user and folders; change
them in `deploy/` if yours differ.

## How it stays reliable

- **It remembers songs, not counts.** Each song is tracked by its YouTube id in
  `state.db` and is only "done" once its file has been seen in the library.
- **Failures are retried** after 10 min, 30 min, 2 h, 6 h, then daily, for as long as the
  song is on record. Unavailable videos are rechecked weekly.
- **Jellyfin never sees half a song.** Work happens in `beets/.jellysync-work`; the last
  step is a rename on the same disk. Existing files are never overwritten.
- **yt-dlp keeps itself current.** Updates must pass a test against YouTube before they
  replace the working version.
- **Nothing can hang.** Every program it runs has a time limit.
- **The mirror (optional, off here) cannot wipe the server.** It refuses if the local library looks emptied or
  if more than `max_delete` files would go.
- **It speaks up.** A lasting problem gives a desktop notice, and one more when it is fixed.
- Taking a song off a playlist never deletes the music.

## Layout

`jellysync/` the program: `engine` (one sync pass), `youtube`, `library` (beets and folders),
`store` (SQLite), `mirror`, `runtime` (yt-dlp updates), `health`, `config`, `proc`.
`deploy/` services. `tests/` run with `python3 -m unittest discover tests`.

`archive/` holds the original programs by Olen Nasser, exactly as they were on 2026-12-24.
