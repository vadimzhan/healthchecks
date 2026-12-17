from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    dsn: str
    secret: str
    allow_private_ips: bool = False
    concurrency: int = 10
    # The same time limit as in the monolith: a receiver that was
    # fast enough before the migration must stay fast enough after it.
    timeout: int = 30
    # Must be longer than `timeout`, otherwise a slow attempt could be taken over
    # by another worker while it is still running.
    lease: int = 60
    max_attempts: int = 8
    backoff_base: float = 5.0
    backoff_cap: float = 900.0
    poll_interval: float = 0.5

    def __post_init__(self) -> None:
        if not self.secret:
            raise ValueError("DELIVERY_SECRET is not set")
        if self.lease <= self.timeout:
            raise ValueError("DELIVERY_LEASE must be greater than DELIVERY_TIMEOUT")


def from_env() -> Config:
    def number(name: str, default: float) -> float:
        return float(os.getenv(name, default))

    return Config(
        dsn=os.getenv("DELIVERY_DSN", "dbname=delivery"),
        secret=os.getenv("DELIVERY_SECRET", ""),
        allow_private_ips=os.getenv("DELIVERY_ALLOW_PRIVATE_IPS") == "True",
        concurrency=int(number("DELIVERY_CONCURRENCY", 10)),
        timeout=int(number("DELIVERY_TIMEOUT", 30)),
        lease=int(number("DELIVERY_LEASE", 60)),
        max_attempts=int(number("DELIVERY_MAX_ATTEMPTS", 8)),
        backoff_base=number("DELIVERY_BACKOFF_BASE", 5),
        backoff_cap=number("DELIVERY_BACKOFF_CAP", 900),
        poll_interval=number("DELIVERY_POLL_INTERVAL", 0.5),
    )
