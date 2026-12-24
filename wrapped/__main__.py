import argparse
import sqlite3
import sys
import time

from . import auto, collect, paths, report, source


def main(argv=None):
    parser = argparse.ArgumentParser(prog="wrapped", description="Yearly listening recap.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("collect", help="save new plays (safe to run often)")
    one = commands.add_parser("report", help="build the page for a year")
    one.add_argument("year", type=int)
    one.add_argument("--out", help="output file (default: the reports folder)")
    one.add_argument("--no-genres", action="store_true", help="do not ask MusicBrainz")
    commands.add_parser("auto", help="build the year's page from 1 December")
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
            print(report.build(where, args.year, args.out, not args.no_genres))
        else:
            built = auto.run(where, time.time())
            if built:
                print(built)
    except (source.SourceError, report.NoData, sqlite3.Error, OSError) as error:
        print(f"wrapped {args.command}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
