"""The contract with the monolith. See contracts/ in the root of the repository."""

from __future__ import annotations

import hashlib
import hmac
import time
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

MAX_CLOCK_SKEW = 300


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: Literal["get", "post", "put"]
    url: str = Field(pattern=r"^https?://")
    headers: dict[str, str]
    body: str | None


class PermanentFailure(BaseModel):
    status: int
    body: str | None = None


class DeliveryRequested(BaseModel):
    # Unknown top-level fields are ignored, so the monolith
    # can add new fields without breaking an older service.
    type: Literal["alert.delivery.requested.v1"]
    id: UUID
    kind: str
    status: Literal["up", "down"]
    # Deliveries with the same key go out one at a time, in the order of `sequence`.
    # Otherwise a retried "down" could arrive after a newer "up".
    ordering_key: str
    sequence: int
    callback_url: str = Field(pattern=r"^https?://")
    request: Request
    permanent_failures: list[PermanentFailure] = []


def sign(secret: str, timestamp: int, body: bytes) -> str:
    msg = str(timestamp).encode() + b"." + body
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def signed_headers(secret: str, body: bytes) -> dict[str, str]:
    timestamp = int(time.time())
    return {
        "Content-Type": "application/json",
        "X-Delivery-Timestamp": str(timestamp),
        "X-Delivery-Signature": sign(secret, timestamp, body),
    }


def verify(secret: str, timestamp: str, signature: str, body: bytes) -> bool:
    if not secret or not timestamp.isdigit():
        return False
    if abs(time.time() - int(timestamp)) > MAX_CLOCK_SKEW:
        return False
    return hmac.compare_digest(sign(secret, int(timestamp), body), signature)
