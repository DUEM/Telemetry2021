#!/usr/bin/env bash
# Start the live telemetry receiver (python3 -m Receiver.LiveTelemetry).
#
# Activates the virtual environment ~/virtualenvs/telemetry (see README.md,
# "First-time setup") and runs the receiver from the top of the repository,
# wherever this script is started from. Any arguments are passed on to the
# receiver, e.g. --dbc-set DUSC2023-WSC-2023 to decode with an older car's DBC
# files (-h lists the options). Works with bash, or with sh (dash on Ubuntu): ./RunTelem.sh or sh RunTelem.sh

VENV="$HOME/virtualenvs/telemetry"

if [ ! -f "$VENV/bin/activate" ]; then
    echo "ERROR: virtual environment not found: $VENV/bin/activate" >&2
    echo "Create it first (see README.md, First-time setup):" >&2
    echo "    python3 -m venv $VENV" >&2
    echo "    source $VENV/bin/activate" >&2
    echo "    pip install -r Receiver/requirements.txt" >&2
    exit 1
fi

# shellcheck source=/dev/null
. "$VENV/bin/activate" || { echo "ERROR: could not activate $VENV" >&2; exit 1; }

# Run from the repository root so the Receiver package is found
cd "$(dirname "$(readlink -f "$0")")" || exit 1

exec python3 -m Receiver.LiveTelemetry "$@"
