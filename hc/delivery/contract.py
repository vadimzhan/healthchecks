"""The contract between the monolith and the delivery service.

The service has its own copy of `sign` and `verify`. Both copies are checked against
the same file, contracts/delivery-request.v1.example.json, in both test suites.

"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any

from hc.api.transports import OutgoingRequest

EVENT_TYPE = "alert.delivery.requested.v1"
MAX_CLOCK_SKEW = 300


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


def make_event(
    *,
    event_id: str,
    kind: str,
    status: str,
    ordering_key: str,
    sequence: int,
    callback_url: str,
    request: OutgoingRequest,
    permanent_failures: tuple[tuple[int, str | None], ...] = (),
) -> dict[str, Any]:
    headers = dict(request.headers)
    body = request.data.decode() if request.data is not None else None
    if request.json is not None:
        body = json.dumps(request.json)
        headers["Content-Type"] = "application/json"

    return {
        "type": EVENT_TYPE,
        "id": event_id,
        "kind": kind,
        "status": status,
        "ordering_key": ordering_key,
        "sequence": sequence,
        "callback_url": callback_url,
        "request": {
            "method": request.method,
            "url": request.url,
            "headers": headers,
            "body": body,
        },
        "permanent_failures": [
            {"status": code, "body": text} for code, text in permanent_failures
        ],
    }
