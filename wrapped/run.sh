#!/bin/sh
# Runs wrapped with the system Python from any directory.
here=$(dirname "$(dirname "$(readlink -f "$0")")")
PYTHONPATH="$here" PYTHONDONTWRITEBYTECODE=1 exec /usr/bin/python3 -P -m wrapped "$@"
