#!/bin/sh
# Starts jellysync with the system Python; it needs no packages of its own.
here=$(dirname "$(readlink -f "$0")")
# -P: never load a jellysync folder that happens to be in the current directory.
PYTHONPATH="$here" PYTHONDONTWRITEBYTECODE=1 exec /usr/bin/python3 -P -m jellysync "$@"
