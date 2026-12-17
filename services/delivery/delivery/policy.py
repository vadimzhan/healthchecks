"""Decisions, without any input or output: what a response means, when to retry."""

from __future__ import annotations

import random
from enum import Enum

from delivery.contract import PermanentFailure

# The same list as in the monolith, hc.api.transports.HttpTransport
SUCCESS = (200, 201, 202, 204, 205)


class Verdict(Enum):
    DELIVERED = "delivered"
    RETRY = "retry"
    PERMANENT = "permanent"


def classify(status: int, body: bytes, rules: list[PermanentFailure]) -> Verdict:
    if status in SUCCESS:
        return Verdict.DELIVERED

    for rule in rules:
        if rule.status == status and rule.body in (None, body.decode(errors="replace")):
            return Verdict.PERMANENT

    return Verdict.RETRY


def backoff(attempt: int, base: float, cap: float) -> float:
    """Return the pause after failed attempt number `attempt` (1, 2, 3, ...).

    The pause triples every time: 5s, 15s, 45s, ... The random part (+-20%) keeps
    retries from arriving all at once when a receiver comes back after an outage.

    """

    return min(cap, base * 3.0 ** (attempt - 1)) * random.uniform(0.8, 1.2)
