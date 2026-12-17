from __future__ import annotations

import json
from typing import Any

import pytest
from conftest import CONTRACTS
from pydantic import ValidationError

from delivery.config import Config, from_env
from delivery.contract import DeliveryRequested, PermanentFailure, sign, verify
from delivery.policy import Verdict, backoff, classify
from delivery.sender import SendError, send

RULES = [
    PermanentFailure(status=404),
    PermanentFailure(status=400, body="invalid_token"),
]


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, b"", Verdict.DELIVERED),
        (204, b"", Verdict.DELIVERED),
        (203, b"", Verdict.RETRY),  # same as in the monolith
        (500, b"", Verdict.RETRY),
        (404, b"anything", Verdict.PERMANENT),
        (400, b"invalid_token", Verdict.PERMANENT),
        (400, b"something else", Verdict.RETRY),
        (400, b"\xff", Verdict.RETRY),
    ],
)
def test_classify(status: int, body: bytes, expected: Verdict) -> None:
    assert classify(status, body, RULES) == expected


def test_backoff_grows_and_is_capped() -> None:
    for attempt, middle in [(1, 5), (2, 15), (3, 45), (7, 900), (50, 900)]:
        assert middle * 0.8 <= backoff(attempt, 5, 900) <= middle * 1.2


def test_all_attempts_fit_into_stale_interval() -> None:
    """The monolith publishes an event again if there is no outcome for an hour."""

    c = Config(dsn="", secret="s")
    pauses = [
        min(c.backoff_cap, c.backoff_base * 3 ** (n - 1)) * 1.2
        for n in range(1, c.max_attempts)
    ]
    assert sum(pauses) + c.max_attempts * c.timeout < 3600


def test_signature_matches_the_example() -> None:
    doc = json.loads((CONTRACTS / "signature.example.json").read_text())
    result = sign(doc["secret"], doc["timestamp"], doc["body"].encode())
    assert result == doc["signature"]


def test_verify_rejects_old_and_malformed() -> None:
    assert not verify("s", "1700000000", sign("s", 1700000000, b""), b"")
    assert not verify("s", "", "", b"")
    assert not verify("", "1", "", b"")


def test_schema_file_is_up_to_date(example: dict[str, Any]) -> None:
    schema = json.loads((CONTRACTS / "delivery-request.v1.schema.json").read_text())
    assert schema == DeliveryRequested.model_json_schema()
    DeliveryRequested.model_validate(example)


def test_contract_is_tolerant_to_new_fields(example: dict[str, Any]) -> None:
    DeliveryRequested.model_validate({**example, "added_later": 1})
    with pytest.raises(ValidationError):
        DeliveryRequested.model_validate({**example, "callback_url": "file:///etc"})


def test_config_rejects_unsafe_values(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError):
        Config(dsn="", secret="")
    with pytest.raises(ValueError):
        Config(dsn="", secret="s", timeout=60, lease=60)
    monkeypatch.setenv("DELIVERY_SECRET", "s")
    assert from_env().max_attempts == 8


def test_sender_blocks_private_ips() -> None:
    with pytest.raises(SendError, match="private IP"):
        send("get", "http://localhost:1/", {}, None, timeout=2, allow_private_ips=False)


def test_sender_reports_connection_errors() -> None:
    with pytest.raises(SendError, match="Connection failed"):
        send("get", "http://127.0.0.1:1/", {}, None, timeout=2, allow_private_ips=True)
