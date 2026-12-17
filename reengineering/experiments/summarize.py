"""Summarize results.jsonl: python summarize.py results.jsonl > summary.json"""

import json
import sys
from collections import defaultdict
from pathlib import Path


def main(path: str) -> None:
    groups = defaultdict(list)
    for line in Path(path).read_text().splitlines():
        r = json.loads(line)
        groups[r["scenario"], r["receiver_delay"], r["mode"]].append(r)

    result = []
    for (scenario, delay, mode), runs in sorted(groups.items()):
        expected = sum(r["expected"] for r in runs)
        lost = sum(r["lost"] for r in runs)
        crashes = sum(r["host_crashes"] for r in runs)
        row = {
            "scenario": scenario,
            "receiver_delay": delay,
            "mode": mode,
            "runs": len(runs),
            "expected": expected,
            "lost": lost,
            "lost_percent": round(100 * lost / expected, 1),
            "lost_min_max": [
                min(r["lost"] for r in runs),
                max(r["lost"] for r in runs),
            ],
            "duplicates": sum(r["duplicates"] for r in runs),
            "host_crashes": crashes,
        }
        if crashes:
            row["lost_per_crash"] = round(lost / crashes, 2)
        if scenario == "crash":
            # Little's law. In run.py, 80 checks go down in 60 s, with 3 channels each.
            # While channel 1 is waiting, 2 others are not sent yet, then 1, then 0,
            # so a crash loses on average (80 / 60) * delay * (2 + 1 + 0) notifications.
            row["predicted_per_crash"] = round(80 / 60 * delay * 3, 2)
        for key in ("latency_webhook", "latency_stays_in_monolith"):
            values = [r[key] for r in runs if r[key]]
            if values:
                # The average over runs of the percentile in each run
                row[key] = {
                    k: round(sum(v[k] for v in values) / len(values), 2)
                    for k in ("p50", "p95", "max")
                }
        result.append(row)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main(sys.argv[1])
