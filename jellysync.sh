#!/bin/sh
# Starts jellysync with the system Python; it needs no packages of its own.
here=$(dirname "$(readlink -f "$0")")
PYTHONPATH="$here" PYTHONDONTWRITEBYTECODE=1 exec /usr/bin/python3 -m jellysync "$@"
