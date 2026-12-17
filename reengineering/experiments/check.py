"""Fail the build if any experiment in the given file lost an alert."""

import json
import sys
from pathlib import Path

failed = False
for line in Path(sys.argv[1]).read_text().splitlines():
    r = json.loads(line)
    ok = r["lost"] == 0 and r["flips_unprocessed"] == 0
    failed |= not ok
    print(
        "OK  " if ok else "FAIL",
        f"{r['scenario']}: {r['delivered']}/{r['expected']} delivered, "
        f"{r['lost']} lost, {r['duplicates']} duplicates, {r['host_crashes']} crashes",
    )
sys.exit(failed)
