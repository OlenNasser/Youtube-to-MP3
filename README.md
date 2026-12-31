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
| `./jellysync.sh album LINK` | Download a whole album, from a link to it or to any song on it |
| `./jellysync.sh test-notice` | Send a trial message to the desktop and Discord |
| `./jellysync.sh retry` | Try failed songs again on the next pass |
| `./jellysync.sh update --rollback` | Go back to the previous yt-dlp |

Settings are in `config.toml` (see `config.example.toml`). To add a playlist, add a
`[[playlist]]` section; the next pass picks it up.

Logs: `journalctl -u jellysync -u jellysync-mirror -u jellysync-update`

## Whole albums, from anywhere

Give a playlist `mode = "albums"` in `config.toml`. In YouTube Music, save an album (or just
one song from it) to that playlist. Within 10 minutes the whole album is on its way into
`Artist/Album/`, with cover, year and track numbers. Songs the folder already has are kept.

Prefer saving the album itself: a single song can also belong to a compilation. The playlist
must be public or unlisted. You can empty it whenever you like; nothing is deleted.

`[artist_folders]` maps an artist to a differently named folder, such as Kanye West to `Kanye`.

## Your year in music

`wrapped/` makes a yearly recap from what was played on Jellyfin. Every sync saves new plays in
`~/.local/state/jellysync/wrapped/history.db`, because Jellyfin's Playback Reporting plugin only
keeps about three months. From 1 December the page is rebuilt daily as `wrapped/reports/YEAR.html`
in the same folder. With `recap_dir` set,
it is also made into a video there on 1 December, refreshed weekly and finished in January. The folder
`streams/Wrapped` in Jellyfin's Stream library is a link to it. This needs Google Chrome and ffmpeg.
By hand: `wrapped/run.sh report 2026` or `wrapped/run.sh video 2026 FOLDER`. To leave out a loop that was
left running: `wrapped/run.sh ignore "2027-03-01 22:00" "2027-03-02 12:30" "Song title"`. The history stays on this
PC; only artist names are sent out, to MusicBrainz, to look up genres.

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
  With `discord_webhook` set, both also go to a Discord channel. If one of the two cannot be reached, only
  that one is tried again.
- **One copy per recording.** When an album contains a song you had as a single, the single is
  moved to `beets/.replaced-singles`, unless it is a favourite or in a Jellyfin playlist of
  your own (the self-updating "[Smart]" ones do not count). A new single is skipped if an album
  already has it. Titles, length and audio must all match.
- **Lyrics.** Songs that Jellyfin has no lyrics for are looked up on LRCLIB (only artist and
  title are sent) and saved next to the song. Misses are tried again after a day, a week, then monthly.
- Taking a song off a playlist never deletes the music.

## Layout

`jellysync/` the program: `engine` (one sync pass), `youtube`, `library` (beets and folders),
`store` (SQLite), `albums` (with `ytmusic_helper`), `singles`, `lyrics`, `mirror`, `runtime` (yt-dlp updates), `health`, `config`, `proc`.
`deploy/` services. `tests/` run with `python3 -m unittest discover tests`.

`main.py` is the original program by Olen Nasser. The setup jellysync replaced is kept privately, outside this
repository; `deploy/rollback.sh` needs it.
