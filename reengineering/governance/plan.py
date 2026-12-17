"""Compute the estimate, the schedule and the decision matrix from the CSV files.

python plan.py > ../evidence/plan.json
"""

from __future__ import annotations

import csv
import json
import math
import random
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).parent
# Assumptions of the plan, not measurements:
START = date(2027, 1, 11)
ENGINEERS = 2
FOCUS = 0.7  # the rest goes to reviews, meetings, support
# The rollout contains waiting: a 7-day soak test and 14 days in production
MIN_WEEKS = {"Rollout": 4}
WEIGHTS = {
    "reliability": 0.30,
    "isolation": 0.20,
    "reversibility": 0.15,
    "effort": 0.10,
    "operations": 0.15,
    "maintainability": 0.10,
}


def read(name: str) -> list[dict[str, str]]:
    with (HERE / name).open() as f:
        return list(csv.DictReader(f))


def pert(rows: list[dict[str, str]]) -> dict[str, float]:
    mean = variance = 0.0
    for r in rows:
        o, m, p = (float(r[k]) for k in ("optimistic", "likely", "pessimistic"))
        mean += (o + 4 * m + p) / 6
        variance += ((p - o) / 6) ** 2
    sigma = math.sqrt(variance)
    return {
        "items": len(rows),
        "mean": round(mean, 1),
        "sigma": round(sigma, 1),
        "p95": round(mean + 1.645 * sigma, 1),
    }


def score(alternative: dict[str, str], weights: dict[str, float]) -> float:
    return sum(w * float(alternative[k]) for k, w in weights.items())


def main() -> None:
    backlog, alternatives = read("backlog.csv"), read("alternatives.csv")
    epics: dict[str, list[dict[str, str]]] = {}
    for row in backlog:
        epics.setdefault(row["epic"], []).append(row)

    capacity = ENGINEERS * FOCUS  # person-days per working day
    schedule, day = [], START
    for name, rows in epics.items():
        days = math.ceil(pert(rows)["p95"] / capacity)
        # Phases begin on Mondays: round up to whole weeks
        weeks = max(math.ceil(days / 5), MIN_WEEKS.get(name, 1))
        end = day + timedelta(days=weeks * 7 - 3)
        schedule.append(
            {"phase": name, "start": str(day), "end": str(end), "weeks": weeks}
        )
        day += timedelta(days=weeks * 7)

    # Sensitivity: how often does each alternative win if the weights are random?
    rnd, wins, runs = (
        random.Random(0),
        dict.fromkeys((a["alternative"] for a in alternatives), 0),
        20000,
    )
    for _ in range(runs):
        raw = {k: rnd.expovariate(1) for k in WEIGHTS}
        weights = {k: v / sum(raw.values()) for k, v in raw.items()}
        best = max(alternatives, key=lambda a: score(a, weights))
        wins[best["alternative"]] += 1

    print(
        json.dumps(
            {
                "estimate_by_epic": {k: pert(v) for k, v in epics.items()},
                "estimate_prototype": pert(
                    [r for r in backlog if r["status"] == "Prototype"]
                ),
                "estimate_planned": pert(
                    [r for r in backlog if r["status"] == "Planned"]
                ),
                "estimate_total": pert(backlog),
                "schedule": schedule,
                "weights": WEIGHTS,
                "scores": {
                    a["alternative"]: round(score(a, WEIGHTS), 2) for a in alternatives
                },
                "wins_with_random_weights": {
                    k: round(v / runs, 3) for k, v in wins.items()
                },
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
