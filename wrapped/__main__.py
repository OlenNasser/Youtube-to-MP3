import argparse
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from . import auto, collect, film, paths, report, source


def main(argv=None):
    parser = argparse.ArgumentParser(prog="wrapped", description="Yearly listening recap.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("collect", help="save new plays (safe to run often)")
    one = commands.add_parser("report", help="build the page for a year")
    one.add_argument("year", type=int)
    one.add_argument("--out", help="output file (default: the reports folder)")
    one.add_argument("--no-genres", action="store_true", help="do not ask MusicBrainz")
    one.add_argument("--web", action="store_true", help="for publishing as a private page on claude.ai")
    yearly = commands.add_parser("auto", help="build the year's page (and video) from 1 December")
    yearly.add_argument("--video", type=Path, metavar="FOLDER", help="also make a video there, for Jellyfin")
    movie = commands.add_parser("video", help="make the video for a year now")
    movie.add_argument("year", type=int)
    movie.add_argument("folder", type=Path)
    skip = commands.add_parser("ignore", help="leave out one song between two times, such as a loop left running")
    skip.add_argument("first", help='for example "2027-03-01 22:00"')
    skip.add_argument("last")
    skip.add_argument("title")
    args = parser.parse_args(argv)
    where = paths.from_env()
    try:
        if args.command == "collect":
            result = collect.collect(where)
            if result["gap"]:
                print(f"warning: collection was off too long; plays in {result['gap']} are lost",
                      file=sys.stderr)
            if result["added"] or result["updated"]:
                print(f"added {result['added']}, updated {result['updated']}")
        elif args.command == "report":
            print(report.build(where, args.year, args.out, not args.no_genres, args.web))
        elif args.command == "video":
            print(auto.video(where, args.year, args.folder))
        elif args.command == "ignore":
            print(f"{report.ignore(where, args.first, args.last, args.title)} plays are now left out in total")
        else:
            built = [auto.run(where, time.time())]
            if args.video:
                built.append(auto.run_video(where, time.time(), args.video))
            for file in filter(None, built):
                print(file)
    except (source.SourceError, report.NoData, film.FilmError, subprocess.SubprocessError, sqlite3.Error, OSError) as error:
        print(f"wrapped {args.command}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
