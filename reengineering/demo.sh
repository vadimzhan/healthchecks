#!/bin/bash
# Live demonstration: the same host crashes for the original and the new version.
# Takes about 3 minutes, plus the installation on the first run.
#
# Needs Python 3.12 and PostgreSQL 16. If PGHOST is not set, starts PostgreSQL in Docker.
set -euo pipefail
cd "$(dirname "$0")/.."
PYTHON=${PYTHON:-python3.12}
WORK=${TMPDIR:-/tmp}/healthchecks-demo
mkdir -p "$WORK"

if [ ! -x "$WORK/venv/bin/python" ]; then
    echo "Installing dependencies..."
    "$PYTHON" -m venv "$WORK/venv"
    "$WORK/venv/bin/pip" install -q -r requirements.txt -r services/delivery/requirements.txt
fi
if [ ! -d "$WORK/baseline" ]; then
    git worktree prune
    git worktree add -q --detach "$WORK/baseline" 484ecda4 # release v5.1
fi
if [ -z "${PGHOST:-}" ]; then
    export PGHOST=127.0.0.1 PGPORT=55432 PGUSER=postgres
    if ! docker start healthchecks-demo-db > /dev/null 2>&1; then
        docker run -d --name healthchecks-demo-db -p 127.0.0.1:55432:5432 \
            -e POSTGRES_HOST_AUTH_METHOD=trust postgres:16 > /dev/null
    fi
    until docker exec healthchecks-demo-db pg_isready -q -h 127.0.0.1; do sleep 1; done
fi
[ "${1:-}" = --prepare ] && echo "Ready. Run $0 to start the demonstration." && exit

run() { # mode, code to test, port, seconds to wait at the end
    "$WORK/venv/bin/python" reengineering/experiments/run.py --progress --scenario crash --delay 1 \
        --mode "$1" --repo "$2" --port "$3" --wait "$4" --out "$WORK/out" > "$WORK/$1.txt" 2>&1 &
}
echo "240 notifications, 10 crashes of the whole host (SIGKILL), receiver latency 1 s"
rm -f "$WORK"/*.txt
run legacy "$WORK/baseline" 9300 25
LEGACY=$!
run service . 9400 170
SERVICE=$! TAIL=
trap 'kill $LEGACY $SERVICE $TAIL 2> /dev/null || true' EXIT
sleep 1
tail -q -n +1 -f "$WORK/legacy.txt" "$WORK/service.txt" | grep --line-buffered crash\  &
TAIL=$!
wait $LEGACY
wait $SERVICE
sleep 1

report() {
    tail -n 1 "$WORK/$1.txt" | "$WORK/venv/bin/python" -c "
import json, sys
r = json.load(sys.stdin)
print(f\"{sys.argv[1]:8} delivered {r['delivered']}/{r['expected']}, LOST {r['lost']}, duplicates {r['duplicates']}\")" "$2"
}
echo
report legacy "BEFORE"
report service "AFTER"
