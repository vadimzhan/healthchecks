"""Operator's tool: python -m delivery.cli stats | dead | replay ID | prune DAYS"""

from __future__ import annotations

import json
import sys
from uuid import UUID

from delivery.config import from_env
from delivery.store import Store


def main(argv: list[str]) -> int:
    store = Store(from_env().dsn)
    try:
        match argv:
            case ["stats"]:
                print(json.dumps(store.stats()))
            case ["dead"]:
                for row in store.dead_letters():
                    print(json.dumps(row, default=str))
            case ["replay", id]:
                found = store.replay(UUID(id))
                print("scheduled" if found else "not found among dead letters")
                return 0 if found else 1
            case ["prune", days]:
                print(f"deleted {store.prune(int(days))}")
            case _:
                print(__doc__)
                return 2
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
